// SPDX-FileCopyrightText: 2026 JigSawFr
// SPDX-License-Identifier: MIT

// The consoles of tools/fleet_bench.py: each downloads the same big file as a real one does, in pieces over a few
// connections, every request signed with its own key (Lantern § 5.4). Beside them, a probe asks for the discovery
// document ten times a second: how long it waits is what another console feels. One JSON object on the standard output.
//
// With -shop, it is instead the remote shop a cold game comes from: a Tinfoil index of one file, its bytes, and /sent,
// how many of them it gave.
package main

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type device struct {
	Token string `json:"token"` // bound to the key below
	Seed  string `json:"seed"`
}

type fleet struct {
	File    string   `json:"file"`
	Size    int64    `json:"size"`
	Probe   string   `json:"probe"` // a token without a key
	Devices []device `json:"devices"`
}

type console struct {
	authorization string
	key           ed25519.PrivateKey
	keyID         string
}

func newConsole(d device) console {
	seed, err := base64.StdEncoding.DecodeString(d.Seed)
	if err != nil || len(seed) != ed25519.SeedSize {
		log.Fatal("a device's seed is not 32 bytes in base64")
	}
	key := ed25519.NewKeyFromSeed(seed)
	id := sha256.Sum256(key.Public().(ed25519.PublicKey))
	return console{"Bearer " + d.Token, key, base64.RawURLEncoding.EncodeToString(id[:])}
}

func (c console) sign(r *http.Request) {
	nonce := make([]byte, 16)
	if _, err := rand.Read(nonce); err != nil {
		log.Fatal(err)
	}
	params := fmt.Sprintf(`("@method" "@target-uri" "authorization");created=%d;nonce="%s";keyid="%s";alg="ed25519"`,
		time.Now().Unix(), base64.RawURLEncoding.EncodeToString(nonce), c.keyID)
	base := fmt.Sprintf("\"@method\": %s\n\"@target-uri\": %s\n\"authorization\": %s\n\"@signature-params\": %s",
		r.Method, r.URL, c.authorization, params)
	r.Header.Set("Authorization", c.authorization)
	r.Header.Set("Signature-Input", "lantern="+params)
	r.Header.Set("Signature", "lantern=:"+base64.StdEncoding.EncodeToString(ed25519.Sign(c.key, []byte(base)))+":")
}

// bucket spaces bytes out, so that no more than `rate` of them pass in a second, however many readers share it.
type bucket struct {
	sync.Mutex
	rate float64
	next time.Time
}

// line is a bucket of so many MB/s; nil, which never waits, for 0.
func line(mbs float64) *bucket {
	if mbs <= 0 {
		return nil
	}
	return &bucket{rate: mbs * 1e6}
}

func (b *bucket) wait(ctx context.Context, n int) {
	if b == nil {
		return
	}
	b.Lock()
	if now := time.Now(); b.next.Before(now) {
		b.next = now
	}
	at := b.next
	b.next = at.Add(time.Duration(float64(n) / b.rate * float64(time.Second)))
	b.Unlock()
	pause(ctx, time.Until(at))
}

// paced reads no faster than each of its lines lets it: the network then holds the server back, as a slow console does.
type paced struct {
	ctx   context.Context
	from  io.Reader
	lines []*bucket
}

func (p paced) Read(b []byte) (int, error) {
	n, err := p.from.Read(b[:min(len(b), 64<<10)])
	for _, l := range p.lines {
		l.wait(p.ctx, n)
	}
	return n, err
}

// shop serves one file and its index, and counts what it sends.
func shop(address, path string, mbs float64) {
	var sent atomic.Int64
	out := line(mbs)
	http.HandleFunc("GET /index.json", func(w http.ResponseWriter, _ *http.Request) {
		info, err := os.Stat(path)
		if err != nil {
			http.Error(w, "gone", http.StatusNotFound)
			return
		}
		file := map[string]any{"url": "/files/" + url.PathEscape(filepath.Base(path)), "size": info.Size()}
		_ = json.NewEncoder(w).Encode(map[string]any{"files": []any{file}})
	})
	http.HandleFunc("GET /files/", func(w http.ResponseWriter, r *http.Request) {
		http.ServeFile(sending{w, r.Context(), out, &sent}, r, path)
	})
	http.HandleFunc("GET /sent", func(w http.ResponseWriter, _ *http.Request) { fmt.Fprint(w, sent.Load()) })
	log.Fatal(http.ListenAndServe(address, nil))
}

type sending struct {
	http.ResponseWriter
	ctx  context.Context
	out  *bucket
	sent *atomic.Int64
}

func (s sending) Write(p []byte) (int, error) {
	s.out.wait(s.ctx, len(p))
	n, err := s.ResponseWriter.Write(p)
	s.sent.Add(int64(n))
	return n, err
}

// counted adds what is written to it to two counters while the piece arrives.
type counted struct{ all, own *atomic.Int64 }

func (c counted) Write(p []byte) (int, error) {
	c.all.Add(int64(len(p)))
	c.own.Add(int64(len(p)))
	return len(p), nil
}

// samples are times in milliseconds, from any goroutine.
type samples struct {
	sync.Mutex
	values []float64
}

func (s *samples) add(d time.Duration) {
	s.Lock()
	defer s.Unlock()
	s.values = append(s.values, float64(d)/float64(time.Millisecond))
}

func (s *samples) reset() {
	s.Lock()
	defer s.Unlock()
	s.values = nil
}

// at is the value below which a part (0 to 1) of the samples are; -1 without any.
func (s *samples) at(part float64) float64 {
	s.Lock()
	defer s.Unlock()
	if len(s.values) == 0 {
		return -1
	}
	sort.Float64s(s.values)
	return s.values[int(part*float64(len(s.values)-1))]
}

func pause(ctx context.Context, d time.Duration) {
	select {
	case <-time.After(d):
	case <-ctx.Done():
	}
}

// dial keeps little unread: what waits in a big buffer has left the server, which a slow console would hold back.
func dial(ctx context.Context, network, address string) (net.Conn, error) {
	conn, err := (&net.Dialer{}).DialContext(ctx, network, address)
	if tcp, ok := conn.(*net.TCPConn); ok {
		err = tcp.SetReadBuffer(256 << 10)
	}
	return conn, err
}

func main() {
	conf := flag.String("fleet", "", "the fleet's file, written by fleet_bench.py")
	base := flag.String("base", "", "the bridge's address")
	downloads := flag.Int("downloads", 1, "consoles downloading at once")
	each := flag.String("connections", "4", "connections of a console; 8,1: of every other one")
	piece := flag.Int64("piece", 2<<20, "bytes asked for at a time")
	speed := flag.Float64("speed", 40, "MB/s of a console at most (0: none)")
	waiting := flag.Int("waiting", 0, "more consoles, that wait their turn while these download")
	server := flag.Float64("line", 0, "MB/s of the server's line, shared by all (0: none)")
	shopAt := flag.String("shop", "", "be the remote shop instead, at this address")
	shopFile := flag.String("shop-file", "", "the file it has")
	warm := flag.Duration("warm", 3*time.Second, "before the measure")
	measure := flag.Duration("measure", 7*time.Second, "how long it is")
	flag.Parse()
	if *shopAt != "" {
		shop(*shopAt, *shopFile, *speed)
	}

	raw, err := os.ReadFile(*conf)
	if err != nil {
		log.Fatal(err)
	}
	var f fleet
	if err := json.Unmarshal(raw, &f); err != nil {
		log.Fatal(err)
	}
	if *downloads+*waiting > len(f.Devices) {
		log.Fatal("more downloads than consoles")
	}

	var numbers []int
	for _, said := range strings.Split(*each, ",") {
		n, err := strconv.Atoi(said)
		if err != nil || n < 1 {
			log.Fatal("connections are numbers, such as 4 or 8,1")
		}
		numbers = append(numbers, n)
	}

	ctx, stop := context.WithTimeout(context.Background(), *warm+*measure)
	defer stop()
	client := &http.Client{Transport: &http.Transport{
		MaxIdleConnsPerHost: 20000, DisableCompression: true, DialContext: dial,
	}}
	shared := line(*server)
	different := map[int64]bool{} // the pieces that arrived, each once
	var bytes, pieces atomic.Int64
	taken := make([]atomic.Int64, *downloads) // by each console
	var first, probe samples                  // until the headers of a piece; until the end of a probe
	var told samples                          // until one that waits is told its place
	var asks atomic.Int64                     // of those that wait
	var mu sync.Mutex
	errors := map[string]int{}
	failed := func(what string) {
		mu.Lock()
		errors[what]++
		mu.Unlock()
		pause(ctx, 200*time.Millisecond)
	}

	var running sync.WaitGroup
	for i := range *downloads {
		c := newConsole(f.Devices[i])
		own, connections := line(*speed), numbers[i%len(numbers)]
		for j := range connections {
			running.Add(1)
			go func() {
				defer running.Done()
				// Not all at the same instant: they would go on in waves, and a wave is not a speed
				pause(ctx, time.Duration(float64(*warm)/2*float64(i*connections+j)/float64(*downloads*connections)))
				at := int64(j) * *piece
				for ctx.Err() == nil {
					if at+*piece > f.Size { // the whole file: again from the start
						at = int64(j) * *piece
					}
					began := time.Now()
					r, err := http.NewRequestWithContext(ctx, http.MethodGet, *base+f.File, nil)
					if err != nil {
						log.Fatal(err)
					}
					c.sign(r)
					r.Header.Set("Lantern-Queue", "?1")
					r.Header.Set("Range", fmt.Sprintf("bytes=%d-%d", at, at+*piece-1))
					answer, err := client.Do(r)
					if err != nil {
						if ctx.Err() == nil {
							failed("connection")
						}
						continue
					}
					if answer.StatusCode != http.StatusPartialContent {
						answer.Body.Close()
						failed(answer.Status)
						continue
					}
					first.add(time.Since(began))
					got, err := io.Copy(counted{&bytes, &taken[i]}, paced{ctx, answer.Body, []*bucket{own, shared}})
					answer.Body.Close()
					if ctx.Err() != nil {
						return
					}
					if err != nil || got != *piece {
						failed("cut")
						continue
					}
					pieces.Add(1)
					mu.Lock()
					different[at] = true
					mu.Unlock()
					at += *piece * int64(connections)
				}
			}()
		}
	}

	for i := range *waiting {
		c := newConsole(f.Devices[*downloads+i])
		running.Add(1)
		go func() {
			defer running.Done()
			// They come once the others download, all of them before the measure
			pause(ctx, time.Duration(float64(*warm)*(0.5+0.4*float64(i)/float64(*waiting))))
			for ctx.Err() == nil {
				began := time.Now()
				r, err := http.NewRequestWithContext(ctx, http.MethodGet, *base+f.File, nil)
				if err != nil {
					log.Fatal(err)
				}
				c.sign(r)
				r.Header.Set("Lantern-Queue", "?1")
				r.Header.Set("Range", "bytes=0-1023")
				answer, err := client.Do(r)
				if err != nil {
					if ctx.Err() == nil {
						failed("connection")
					}
					continue
				}
				answer.Body.Close()
				after, err := strconv.Atoi(answer.Header.Get("Retry-After"))
				if answer.StatusCode != http.StatusServiceUnavailable || err != nil {
					failed("not told to wait: " + answer.Status)
					continue
				}
				told.add(time.Since(began))
				asks.Add(1)
				pause(ctx, time.Duration(after)*time.Second)
			}
		}()
	}

	time.Sleep(*warm)
	first.reset()
	arrived := told.at(0.95) // all of them at once
	told.reset()
	asksBefore := asks.Load()
	speeds := make([]float64, *downloads) // MB/s of each console
	for i := range taken {
		speeds[i] = -float64(taken[i].Load())
	}
	bytesBefore, piecesBefore, began := bytes.Load(), pieces.Load(), time.Now()
	var probes sync.WaitGroup
	for ctx.Err() == nil {
		probes.Add(1)
		go func() {
			defer probes.Done()
			asked := time.Now()
			// Not of `ctx`: one that waits past the end of the measure is what is looked for
			r, err := http.NewRequest(http.MethodGet, *base+"/.well-known/lantern", nil)
			if err != nil {
				log.Fatal(err)
			}
			r.Header.Set("Authorization", "Bearer "+f.Probe)
			answer, err := client.Do(r)
			if err == nil {
				_, err = io.Copy(io.Discard, answer.Body)
				answer.Body.Close()
			}
			if err != nil {
				mu.Lock()
				errors["probe"]++
				mu.Unlock()
				return
			}
			probe.add(time.Since(asked))
		}()
		pause(ctx, 100*time.Millisecond)
	}
	seconds := time.Since(began).Seconds()
	sent, done := bytes.Load()-bytesBefore, pieces.Load()-piecesBefore
	for i := range taken {
		speeds[i] = (speeds[i] + float64(taken[i].Load())) / 1e6 / seconds
	}
	slices.Sort(speeds)
	probes.Wait()
	running.Wait()

	total := 0
	for _, n := range errors {
		total += n
	}
	figures := map[string]any{
		"mb_s": float64(sent) / 1e6 / seconds, "pieces_s": float64(done) / seconds,
		"wait_ms": probe.at(0.5), "wait_p95_ms": probe.at(0.95),
		"first_ms": first.at(0.5), "first_p95_ms": first.at(0.95),
		"slowest_mb_s": speeds[0], "middle_mb_s": speeds[len(speeds)/2], "fastest_mb_s": speeds[len(speeds)-1],
		"errors": total, "what": errors, "different_mb": float64(int64(len(different))**piece) / 1e6,
	}
	if *waiting > 0 {
		figures["told_ms"], figures["told_p95_ms"] = told.at(0.5), told.at(0.95)
		figures["arrived_p95_ms"] = arrived
		figures["asks_s"] = float64(asks.Load()-asksBefore) / seconds
	}
	out, err := json.Marshal(figures)
	if err != nil {
		log.Fatal(err)
	}
	fmt.Println(string(out))
}
