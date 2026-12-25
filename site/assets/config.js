// The configuration writer of the Bridge's page: a few fields in, a docker-compose.yml and a config.toml out, to copy.
// It runs in the page and sends nothing; no password is asked for, the files name the environment variable the
// bridge reads each one from. Without script, the two files of the first values show (tools/build_site.py).
'use strict';

(function () {
  const root = document.getElementById('generator');
  if (!root) return;
  const form = root.querySelector('form');
  const [composeBox, configBox] = root.querySelectorAll('.gen-out code');
  const SHOPS = ['tinfoil', 'ownfoil', 'aerofoil', 'romm'];

  const value = (name) => form.elements[name].value.trim();
  // A shop just ticked shows with the example's address, so that the files say where the real one goes.
  const address = (shop) => value('url-' + shop) || form.elements['url-' + shop].placeholder;
  const quote = (text) => JSON.stringify(text);

  function port() {
    const n = Number.parseInt(value('port'), 10);
    return Number.isInteger(n) && n >= 1 && n <= 65535 ? n : 8080;
  }

  function render() {
    const games = value('games');
    const shops = SHOPS.filter((s) => form.elements['use-' + s].checked);
    for (const shop of SHOPS) root.querySelector('[data-shop="' + shop + '"] .more').hidden = !form.elements['use-' + shop].checked;

    // RomM takes a token, always; the others a user and a password, if they ask for one.
    const secret = (s) => (s === 'romm' ? 'ROMM_TOKEN' : value('user-' + s) ? s.toUpperCase() + '_PASSWORD' : null);
    const secrets = shops.map(secret).filter(Boolean);
    const compose = [
      'services:',
      '  lantern-bridge:',
      '    image: ghcr.io/boreale-labs/lantern-bridge:dev',
      '    restart: unless-stopped',
      '    ports:',
      '      - "' + port() + ':8080"',
      '    volumes:',
      '      - ./config:/config',
    ];
    if (games) compose.push('      - ' + quote(games + ':/games:ro'));
    if (secrets.length) compose.push('    environment:', ...secrets.map((name) => '      - ' + name));
    composeBox.textContent = compose.join('\n') + '\n';

    const config = ['schema = 1', 'name = ' + quote(value('name') || 'Lantern Bridge')];
    if (games) config.push('', '[[sources]]', 'id = "games"', 'kind = "folder"', 'path = "/games"');
    for (const shop of shops) {
      config.push('', '[[sources]]', 'id = ' + quote(shop), 'kind = ' + quote(shop), 'url = ' + quote(address(shop)));
      if (shop === 'romm') config.push('token_env = ' + quote(secret(shop)));
      else if (secret(shop)) config.push('user = ' + quote(value('user-' + shop)), 'password_env = ' + quote(secret(shop)));
    }
    configBox.textContent = config.join('\n') + '\n';
  }

  form.addEventListener('submit', (event) => event.preventDefault());
  form.addEventListener('input', () => { if (window.countEvent) window.countEvent('config'); render(); });
  form.addEventListener('change', render);
  render();
})();

// The step that gives the bridge an HTTPS address: the address typed there goes in each of its blocks. It stays in the page.
(function () {
  const step = document.getElementById('https');
  const field = step && step.querySelector('.address input');
  if (!field) return;
  const EXAMPLE = field.defaultValue;
  const blocks = [...step.querySelectorAll('pre code')].map((code) => [code, code.textContent]);
  const render = () => {
    const to = field.value.trim().replace(/^https?:\/\//i, '').replace(/[/:].*$/, '').replace(/[^A-Za-z0-9.-]/g, '') || EXAMPLE;
    const kind = /^[\d.]+$/.test(to) ? 'IP:' : 'DNS:';
    for (const [code, text] of blocks) code.textContent = text.replaceAll('IP:' + EXAMPLE, kind + to).replaceAll(EXAMPLE, to);
  };
  field.form.addEventListener('submit', (event) => event.preventDefault());
  field.addEventListener('input', render);
  render();
})();
