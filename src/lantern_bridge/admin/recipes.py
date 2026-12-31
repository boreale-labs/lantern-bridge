# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page *Recipes*: what to paste in the programs people already have, with the address of this bridge in it.

A recipe is a few steps and the text to paste; what it needs of the settings is said before it. Each one was tried with
the real program, in the version it names: a change here is tried again before that version is changed. No secret is in
a recipe: a token is made on its own page, and the text says where it goes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from lantern_bridge.api import BASE
from lantern_bridge.config import Config, RommSource

#: A dashboard of Grafana, served beside the style of the pages.
DASHBOARD = "/admin/static/grafana-dashboard.json"
_INTEGRATION = "https://github.com/boreale-labs/boreale-ha"
#: Written in the recipes when the page was opened by an address that only this very machine understands.
STAND_IN = "http://192.0.2.10:8080"


@dataclass(frozen=True, slots=True)
class Paste:
    where: str  # the file or the field (as the program names it), never translated
    text: str


@dataclass(frozen=True, slots=True)
class Need:
    text: str  # English: what to turn on first
    href: str
    met: bool | None  # None: the bridge cannot know


@dataclass(frozen=True, slots=True)
class Recipe:
    key: str
    name: str  # of the program
    what: str  # English: what one gets
    steps: tuple[str, ...]  # English, in order; `pastes` come after them
    pastes: tuple[Paste, ...]
    tried: str  # the version it was tried with
    needs: tuple[Need, ...] = ()
    more: tuple[str, str] | None = None  # English words, and where they lead
    rights: tuple[str, ...] = ()  # the rights of its token, and no other; none: it takes no token


_HOME_ASSISTANT = """\
mqtt:
  - sensor:
      name: "State"
      unique_id: "%(id)s_state"
      state_topic: "%(topic)s/state"
      value_template: "{{ value_json.status }}"
      device_class: enum
      options: ["ok", "warn", "fail"]
      availability_topic: "%(topic)s/availability"
      device: &bridge
        identifiers: ["%(id)s"]
        name: "Lantern Bridge"
        configuration_url: "%(address)s/admin/"
  - sensor:
      name: "Games"
      unique_id: "%(id)s_games"
      state_topic: "%(topic)s/state"
      value_template: "{{ value_json.library.titles }}"
      availability_topic: "%(topic)s/availability"
      device: *bridge
  - sensor:
      name: "Downloads"
      unique_id: "%(id)s_downloads"
      state_topic: "%(topic)s/state"
      value_template: "{{ value_json.traffic.transfers }}"
      state_class: measurement
      availability_topic: "%(topic)s/availability"
      device: *bridge
  - binary_sensor:
      name: "Problem"
      unique_id: "%(id)s_problem"
      state_topic: "%(topic)s/state"
      value_template: "{{ 'ON' if value_json.problems > 0 else 'OFF' }}"
      device_class: problem
      availability_topic: "%(topic)s/availability"
      device: *bridge
  - button:
      name: "Read the sources again"
      unique_id: "%(id)s_rescan"
      command_topic: "%(topic)s/order/rescan"
      availability_topic: "%(topic)s/availability"
      device: *bridge
"""

_PROMETHEUS = """\
scrape_configs:
  - job_name: lantern-bridge
    scheme: %(scheme)s
    static_configs:
      - targets: ["%(host)s"]
"""

_HOMEPAGE = """\
- Games:
    - Lantern Bridge:
        href: %(address)s/admin/
        icon: %(address)s/admin/static/bridge.svg
        siteMonitor: %(address)s/healthz
        widget:
          type: customapi
          url: %(address)s%(api)s/status
          refreshInterval: 30000
          headers:
            Authorization: Bearer {{HOMEPAGE_VAR_BRIDGE_TOKEN}}
          mappings:
            - field: status
              label: State
              remap:
                - value: ok
                  to: Works
                - value: warn
                  to: To check
                - value: fail
                  to: Failing
            - field: library.titles
              label: Games
              format: number
            - field: library.pending
              label: To hash
              format: number
"""


# The recipes that act through the API. `!secret` keeps the token out of the file that is copied around.
_HOME_ASSISTANT_KEYFILE = """\
lantern_bridge_token: "Bearer lbr_…"
"""

_HOME_ASSISTANT_API = """\
rest_command:
  lantern_read_sources:
    url: "%(address)s%(api)s/sources/read"
    method: post
    headers:
      authorization: !secret lantern_bridge_token
  lantern_answer_request:
    url: "%(address)s%(api)s/requests/answers"
    method: post
    headers:
      authorization: !secret lantern_bridge_token
    content_type: "application/json"
    payload: '{"requests": [{{ request | tojson }}], "answer": {{ answer | tojson }}, "reason": {{ reason | tojson }}}'

sensor lantern_bridge:
  - platform: rest
    name: "Lantern requests"
    unique_id: "%(id)s_requests"
    resource: "%(address)s%(api)s/requests?status=open"
    headers:
      authorization: !secret lantern_bridge_token
    value_template: "{{ value_json.total }}"
    json_attributes: ["items"]
    scan_interval: 60

template lantern_bridge:
  - sensor:
      - name: "Lantern oldest request"
        unique_id: "%(id)s_oldest_request"
        state: >-
          {%% set r = (state_attr('sensor.lantern_requests', 'items') or [])[-1:] %%}
          {{ (r[0].get('name') or r[0].title_id) ~ ' (' ~ r[0].account ~ ')' if r else 'none' }}
        attributes:
          request: "{{ (state_attr('sensor.lantern_requests', 'items') or [])[-1:] | map(attribute='id') | join }}"

script lantern_bridge:
  lantern_read_sources:
    alias: "Lantern: read the sources again"
    sequence:
      - action: rest_command.lantern_read_sources
  lantern_request_added:
    alias: "Lantern: the oldest request is added"
    sequence:
      - condition: "{{ state_attr('sensor.lantern_oldest_request', 'request') != '' }}"
      - action: rest_command.lantern_answer_request
        data:
          request: "{{ state_attr('sensor.lantern_oldest_request', 'request') }}"
          answer: "done"
          reason: ""
      - action: homeassistant.update_entity
        target:
          entity_id: sensor.lantern_requests
  lantern_request_declined:
    alias: "Lantern: the oldest request is declined"
    fields:
      reason:
        name: "Why"
        selector:
          text:
    sequence:
      - condition: "{{ state_attr('sensor.lantern_oldest_request', 'request') != '' }}"
      - action: rest_command.lantern_answer_request
        data:
          request: "{{ state_attr('sensor.lantern_oldest_request', 'request') }}"
          answer: "declined"
          reason: "{{ reason | default('') }}"
      - action: homeassistant.update_entity
        target:
          entity_id: sensor.lantern_requests
"""

_ROMM_KEYFILE = """\
lantern_romm_token: "Bearer lbr_…"
"""

# RomM sends no header of its own with a webhook, so Home Assistant holds the token and passes the word on.
_ROMM = """\
rest_command:
  lantern_read_after_romm:
    url: "%(address)s%(api)s/sources/%(source)s/read"
    method: post
    headers:
      authorization: !secret lantern_romm_token

automation lantern_romm:
  - alias: "Lantern: read RomM after its scan"
    triggers:
      - trigger: webhook
        webhook_id: romm-REPLACE-WITH-A-LONG-RANDOM-ID
        allowed_methods: [POST]
        local_only: true
    conditions: "{{ trigger.json.kind == 'scan_completed' }}"
    actions:
      - action: rest_command.lantern_read_after_romm
"""

_ROMM_HOOK = "http://homeassistant.local:8123/api/webhook/romm-REPLACE-WITH-A-LONG-RANDOM-ID"


_ANY: dict[str, Any] = {
    "conditions": {
        "options": {"version": 2, "typeValidation": "loose"},
        "combinator": "and",
        "conditions": [
            {"leftValue": "={{ $json.total }}", "rightValue": 0, "operator": {"type": "number", "operation": "gt"}}
        ],
    },
    "options": {},
}


def _n8n(api: str) -> str:
    """A workflow to paste on the canvas of n8n: a form that lists the requests that wait and answers one. n8n ends an
    expression at the first two closing braces: none may touch inside one."""
    wanted = (
        "={{ JSON.stringify([{fieldLabel: 'Request', fieldType: 'dropdown', requiredField: true, fieldOptions:"
        " {values: $json.items.map(r => ({option: (r.name ?? r.title_id) + ' · ' + r.account + ' · ' + r.id})) } },"
        " {fieldLabel: 'Answer', fieldType: 'dropdown', requiredField: true, fieldOptions:"
        " {values: [{option: 'Added'}, {option: 'Declined'}] } },"
        " {fieldLabel: 'Why, if declined', fieldType: 'text'}]) }}"
    )
    body = (
        "={{ JSON.stringify({requests: [$json.Request.split(' · ').pop()], answer: $json.Answer === 'Added'"
        " ? 'done' : 'declined', reason: $json.Answer === 'Added' ? '' : ($json['Why, if declined'] ?? '')}) }}"
    )
    token = {"authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth"}
    nodes = [
        (
            "Open the form",
            "formTrigger",
            2.2,
            {"authentication": "basicAuth", "formTitle": "Answer a game request", "options": {}},
        ),
        ("Requests that wait", "httpRequest", 4.2, {"url": f"{api}/requests?status=open", **token, "options": {}}),
        ("Any?", "if", 2.2, _ANY),
        ("Choose", "form", 1, {"defineForm": "json", "jsonOutput": wanted, "options": {}}),
        (
            "Answer",
            "httpRequest",
            4.2,
            {
                "method": "POST",
                "url": f"{api}/requests/answers",
                **token,
                "sendBody": True,
                "specifyBody": "json",
                "jsonBody": body,
                "options": {},
            },
        ),
        ("Done", "form", 1, {"operation": "completion", "completionTitle": "Answered", "options": {}}),
        ("Nothing", "form", 1, {"operation": "completion", "completionTitle": "No game request waits", "options": {}}),
    ]
    start, ask, some, choose, answer, done, nothing = (name for name, *_ in nodes)
    # What follows each node, output by output: `Any?` has a second one, for when nothing waits.
    links = {start: [ask], ask: [some], some: [choose, nothing], choose: [answer], answer: [done]}
    workflow = {
        "nodes": [
            {
                "name": name,
                "type": f"n8n-nodes-base.{kind}",
                "typeVersion": version,
                "position": [220 * min(place, 5), 200 * (place // 6)],
                "parameters": parameters,
            }
            for place, (name, kind, version, parameters) in enumerate(nodes)
        ],
        "connections": {
            before: {"main": [[{"node": name, "type": "main", "index": 0}] for name in after]}
            for before, after in links.items()
        },
    }
    return json.dumps(workflow, indent=2, ensure_ascii=False)


def made(config: Config, address: str) -> list[Recipe]:
    """The recipes for this bridge, reached at `address` (`https://games.example.org`)."""
    parts = urlsplit(address)
    given: Mapping[str, Any] = {
        "address": address,
        "scheme": parts.scheme,
        "host": parts.netloc if parts.port else f"{parts.netloc}:{443 if parts.scheme == 'https' else 80}",
        "id": f"lantern_bridge_{config.uid[:8]}",
        "topic": f"{config.mqtt.prefix if config.mqtt is not None else 'lantern-bridge'}/{config.uid}",
        "api": BASE,
        "source": next((one.id for one in config.sources if isinstance(one, RommSource)), "romm"),
    }
    mqtt = Need("The bridge publishes on your broker", "/admin/config/integrations#f-host", config.mqtt is not None)
    metrics = Need("Prometheus may read the bridge", "/admin/config/integrations#f-metrics", config.metrics)
    api = Need("The API is on", "/admin/config/api", config.api.enabled)
    token = Need("A token with the rights named here, and no other", "/admin/config/api/new", None)
    return [
        Recipe(
            "home-assistant",
            "Home Assistant",
            "The state, the games, the downloads, an alert when something is wrong, and a button to read the sources.",
            (
                "Paste this at the end of the file, then restart Home Assistant.",
                "If the file already has a part named mqtt:, add only the lines below it to that part.",
            ),
            (Paste("configuration.yaml", _HOME_ASSISTANT % given),),
            "2026.12.3",
            (mqtt,),
            ("The Boréale integration does more, without a file: it is an early preview.", _INTEGRATION),
        ),
        Recipe(
            "grafana",
            "Grafana",
            "A dashboard: health, speed, consoles, waits, sources.",
            (
                "Paste this in the settings of Prometheus, then start it again.",
                "Give Grafana the file of the dashboard (Dashboards, New, Import), and choose your Prometheus.",
            ),
            (Paste("prometheus.yml", _PROMETHEUS % given),),
            "13.0.2",
            (metrics,),
            ("Download the dashboard", DASHBOARD),
        ),
        Recipe(
            "homepage",
            "Homepage",
            "A tile with the state, the games and what is left to hash.",
            (
                "Give Homepage the token in the variable HOMEPAGE_VAR_BRIDGE_TOKEN.",
                "Paste this in the file, where you want the tile.",
            ),
            (Paste("services.yaml", _HOMEPAGE % given),),
            "2.11.0",
            (api, token),
            rights=("status.read",),
        ),
        Recipe(
            "homarr",
            "Homarr",
            "A tile that opens the bridge, with a dot that says whether it works.",
            ("In Management, Apps, add an app with these fields, then put it on a board with its status check on.",),
            (
                Paste("Name", "Lantern Bridge"),
                Paste("Icon URL", f"{address}/admin/static/bridge.svg"),
                Paste("URL", f"{address}/admin/"),
                Paste("Use different URL for ping", f"{address}/healthz"),
            ),
            "2.17.1",
        ),
        Recipe(
            "uptime-kuma",
            "Uptime Kuma",
            "You are told when the bridge fails, or as soon as something is to be checked.",
            (
                "Add a monitor of the type HTTP(s) - Json Query, with these fields.",
                "To be told only when it fails, take != and fail instead of == and ok.",
            ),
            (
                Paste("URL", f"{address}/healthz"),
                Paste("Json Query Expression", "status"),
                Paste("Expected Value", "ok"),
            ),
            "2.5.13",
        ),
        Recipe(
            "home-assistant-actions",
            "Home Assistant",
            "Read the sources again, see the games asked for and answer them, through the API, without a broker.",
            (
                "Put the token in the file secrets.yaml, after the word Bearer.",
                "Paste the rest at the end of configuration.yaml, then restart Home Assistant.",
                "If the file already has a part named rest_command:, add only the lines below it to that part.",
                "Put the three scripts on a dashboard, beside the sensor of the oldest request. An answer is final.",
            ),
            (
                Paste("secrets.yaml", _HOME_ASSISTANT_KEYFILE),
                Paste("configuration.yaml", _HOME_ASSISTANT_API % given),
            ),
            "2026.12.4",
            (api, token),
            rights=("sources.scan", "requests.read", "requests.answer"),
        ),
        Recipe(
            "n8n",
            "n8n",
            "A form that lists the games asked for, and answers one.",
            (
                "Copy this, and paste it on the canvas of a new workflow.",
                "In the two HTTP Request nodes, make a Header Auth credential: the name Authorization, the value "
                "Bearer then the token.",
                "In the form node at the start, make a Basic Auth credential: the name and password the form asks for.",
                "Publish the workflow, and open the production address of the form. An answer is final.",
            ),
            (Paste("Workflow", _n8n(f"{address}{BASE}")),),
            "3.7.8",
            (api, token),
            rights=("requests.read", "requests.answer"),
        ),
        Recipe(
            "romm",
            "RomM",
            "The bridge reads RomM as soon as a scan of RomM has ended.",
            (
                "RomM cannot send a token, so Home Assistant passes its call on. Put the token in secrets.yaml.",
                "Paste the next part at the end of configuration.yaml, with an id of your own, and restart "
                "Home Assistant.",
                "If the file already has a part named rest_command:, add only the lines below it to that part.",
                "In RomM, as an administrator, add a notification channel of the type Webhook, for the scans, with "
                "this address and the same id. Then run a scan.",
            ),
            (
                Paste("secrets.yaml", _ROMM_KEYFILE),
                Paste("configuration.yaml", _ROMM % given),
                Paste("Webhook URL", _ROMM_HOOK),
            ),
            "5.5.2",
            (api, token),
            rights=("sources.scan",),
        ),
    ]
