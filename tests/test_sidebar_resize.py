"""Regression coverage for the resizable catalogue sidebar.

This module follows the approved sidebar-resize brief exactly:
- static HTML/CSS contract checks for the new separator handle
- a direct `node --check` parse guard for the main inline script
- real DOM behavior checks via a real uvicorn server + real HTTP fetch + jsdom

The jsdom scenarios stub only missing browser geometry / pointer-capture APIs.
They do not short-circuit the production resize logic.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from service_directory.app import create_app
from service_directory.config import (
    FederationConfig,
    HostAddress,
    RegistryConfig,
    Service,
)

NODE_UNAVAILABLE = pytest.mark.skipif(
    shutil.which("node") is None, reason="node not available"
)


def _all_down(url: str) -> bool:
    return False


def _make_config(tmp_path: Path) -> RegistryConfig:
    return RegistryConfig(
        host_addresses=[HostAddress(label="Tailnet", host="10.0.0.1")],
        services=[
            Service(name="Resolve", port=8080, path="/", description="Resolve UI")
        ],
        federation=FederationConfig(
            enabled=True,
            name="local-node",
            description="Test node",
            role="primary",
            base_url="http://10.0.0.1:80",
            state_dir=str(tmp_path / "state"),
            require_write_token=False,
        ),
    )


def _localhost_client(app) -> TestClient:
    return TestClient(app, raise_server_exceptions=True, client=("127.0.0.1", 12345))


def _render_page_html(tmp_path: Path) -> str:
    app = create_app(_make_config(tmp_path), checker=_all_down)
    response = _localhost_client(app).get("/")
    assert response.status_code == 200
    return response.text


def _extract_main_script(html: str) -> str:
    scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    for script in scripts:
        if "service-filter" in script:
            return script
    raise AssertionError("could not find the main inline script block")


def _find_jsdom_root() -> str | None:
    candidates = [
        "/tmp/node_modules/jsdom",
        os.path.join(os.getcwd(), "node_modules", "jsdom"),
    ]
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return None


class _ServerThread:
    """Run the real FastAPI app via uvicorn on an ephemeral localhost port."""

    def __init__(self, app):
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self) -> str:
        self.thread.start()
        for _ in range(200):
            if getattr(self.server, "started", False):
                break
            time.sleep(0.01)
        sockets = self.server.servers[0].sockets
        host, port = sockets[0].getsockname()[:2]
        return f"http://{host}:{port}"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


@pytest.fixture
def running_node(tmp_path: Path):
    app = create_app(_make_config(tmp_path), checker=_all_down)
    server = _ServerThread(app)
    base_url = server.start()
    try:
        yield base_url
    finally:
        server.stop()


def test_sidebar_resize_handle_markup_contract(tmp_path: Path) -> None:
    html = _render_page_html(tmp_path)
    match = re.search(r'<[^>]+id="sidebar-resize-handle"([^>]*)>', html)
    assert match is not None, "missing #sidebar-resize-handle element"
    attrs = match.group(1)
    for expected in (
        'role="separator"',
        'aria-orientation="vertical"',
        'aria-controls="sidebar"',
        'aria-valuemin="220"',
        'aria-valuemax="480"',
        'aria-valuenow="340"',
        'tabindex="0"',
    ):
        assert expected in attrs
    assert "Resize catalogue width" in attrs


def test_sidebar_resize_handle_sits_between_sidebar_and_viewer(tmp_path: Path) -> None:
    html = _render_page_html(tmp_path)
    sidebar_idx = html.index('id="sidebar"')
    handle_idx = html.index('id="sidebar-resize-handle"')
    viewer_idx = html.index('id="viewer"')
    assert sidebar_idx < handle_idx < viewer_idx


def test_sidebar_resize_css_uses_custom_width_and_viewer_min_width(
    tmp_path: Path,
) -> None:
    html = _render_page_html(tmp_path)
    assert "var(--sidebar-width, 340px)" in html
    assert "#viewer { min-width: 0;" in html


def test_sidebar_resize_mobile_css_keeps_stacked_layout_and_hides_handle(
    tmp_path: Path,
) -> None:
    html = _render_page_html(tmp_path)
    assert "@media (max-width: 720px)" in html
    assert (
        "#sidebar { width: 100%; max-width: 100%; border-right: none; border-bottom: 1px solid var(--border); }"
        in html
    )
    assert "#sidebar-resize-handle { display: none; }" in html


@NODE_UNAVAILABLE
def test_sidebar_resize_main_script_parses_as_javascript(tmp_path: Path) -> None:
    html = _render_page_html(tmp_path)
    script = _extract_main_script(html)
    script_path = tmp_path / "sidebar_resize_main_script.js"
    script_path.write_text(script, encoding="utf-8")
    result = subprocess.run(
        ["node", "--check", str(script_path)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr


_JSDOM_DRIVER = r"""
const fs = require("fs");
const { JSDOM } = require(process.argv[2]);
const scenario = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const baseUrl = scenario.base_url;

function rect(left, width, height = 600) {
  return {
    x: left,
    y: 0,
    left,
    top: 0,
    width,
    height,
    right: left + width,
    bottom: height,
    toJSON() {
      return this;
    },
  };
}

function parseInlineWidthPx(value) {
  const match = /(-?\d+(?:\.\d+)?)px/.exec(value || "");
  return match ? Number(match[1]) : null;
}

function setViewportWidth(window, width) {
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    writable: true,
    value: Number(width),
  });
}

(async () => {
  const errors = [];
  const pageResp = await fetch(baseUrl + "/");
  const html = await pageResp.text();
  const dom = new JSDOM(html, {
    runScripts: "dangerously",
    resources: "usable",
    pretendToBeVisual: true,
    url: baseUrl + "/",
    beforeParse(window) {
      setViewportWidth(window, scenario.initial_inner_width || 1024);
      window.fetch = (url, opts) => fetch(new URL(url, baseUrl).toString(), opts);
      window.alert = () => {};
      window.confirm = () => true;
    },
  });
  dom.window.onerror = (msg) => {
    errors.push(String(msg));
  };

  await new Promise((resolve) => setTimeout(resolve, 150));

  const doc = dom.window.document;
  const sidebar = doc.getElementById("sidebar");
  const handle = doc.getElementById("sidebar-resize-handle");
  const viewer = doc.getElementById("viewer");
  const workspace = doc.querySelector(".workspace");

  if (!sidebar || !handle || !viewer || !workspace) {
    throw new Error("missing sidebar resize elements in rendered page");
  }

  const capturedPointers = new Set();
  handle.setPointerCapture = (pointerId) => {
    capturedPointers.add(Number(pointerId));
  };
  handle.releasePointerCapture = (pointerId) => {
    capturedPointers.delete(Number(pointerId));
  };
  handle.hasPointerCapture = (pointerId) => capturedPointers.has(Number(pointerId));

  function workspaceWidth() {
    return Number(scenario.workspace_width || dom.window.innerWidth || 1024);
  }

  function effectiveSidebarWidth() {
    if (sidebar.getAttribute("data-collapsed") === "true") {
      return 0;
    }
    if (dom.window.innerWidth <= 720) {
      return workspaceWidth();
    }
    const inlineWidth = parseInlineWidthPx(sidebar.style.getPropertyValue("--sidebar-width"));
    return inlineWidth === null ? 340 : inlineWidth;
  }

  function effectiveHandleWidth() {
    return handle.hidden ? 0 : 12;
  }

  sidebar.getBoundingClientRect = () => rect(0, effectiveSidebarWidth());
  handle.getBoundingClientRect = () => rect(effectiveSidebarWidth(), effectiveHandleWidth());
  viewer.getBoundingClientRect = () => {
    const width = Math.max(0, workspaceWidth() - effectiveSidebarWidth() - effectiveHandleWidth());
    return rect(effectiveSidebarWidth() + effectiveHandleWidth(), width);
  };
  workspace.getBoundingClientRect = () => rect(0, workspaceWidth());

  function lookup(action) {
    if (action.id) {
      const el = doc.getElementById(action.id);
      if (!el) {
        throw new Error("Missing element #" + action.id);
      }
      return el;
    }
    if (action.selector) {
      const el = doc.querySelector(action.selector);
      if (!el) {
        throw new Error("Missing element " + action.selector);
      }
      return el;
    }
    return handle;
  }

  function dispatchPointer(type, action) {
    const event = new dom.window.Event(type, { bubbles: true, cancelable: true });
    Object.defineProperty(event, "pointerId", { value: Number(action.pointerId || 1) });
    Object.defineProperty(event, "clientX", { value: Number(action.clientX || 0) });
    Object.defineProperty(event, "button", { value: action.button == null ? 0 : Number(action.button) });
    Object.defineProperty(event, "buttons", { value: action.buttons == null ? 1 : Number(action.buttons) });
    Object.defineProperty(event, "isPrimary", { value: action.isPrimary !== false });
    Object.defineProperty(event, "pointerType", { value: action.pointerType || "mouse" });
    lookup(action).dispatchEvent(event);
  }

  function dispatchKey(action) {
    const event = new dom.window.KeyboardEvent("keydown", {
      bubbles: true,
      cancelable: true,
      key: action.key,
    });
    lookup(action).dispatchEvent(event);
  }

  function captureState() {
    return {
      collapsed: sidebar.getAttribute("data-collapsed"),
      renderedWidth: sidebar.style.getPropertyValue("--sidebar-width"),
      effectiveWidth: effectiveSidebarWidth(),
      handleHidden: handle.hidden,
      handleTabIndex: handle.getAttribute("tabindex"),
      handleAriaHidden: handle.getAttribute("aria-hidden"),
      handleAriaValueNow: handle.getAttribute("aria-valuenow"),
      viewerMinWidth: dom.window.getComputedStyle(viewer).minWidth,
      viewerWidth: viewer.getBoundingClientRect().width,
      expandHidden: doc.getElementById("sidebar-expand-btn")?.hidden ?? null,
      collapseExpanded: doc.getElementById("sidebar-collapse-btn")?.getAttribute("aria-expanded"),
      capturedPointers: Array.from(capturedPointers.values()).sort((a, b) => a - b),
      workspaceClassName: workspace.className,
      bodyClassName: doc.body.className,
    };
  }

  const results = {
    pageStatus: pageResp.status,
    snapshots: {},
    jsErrors: errors,
  };

  for (const action of scenario.actions || []) {
    if (action.type === "pointerdown") {
      dispatchPointer("pointerdown", action);
    } else if (action.type === "pointermove") {
      dispatchPointer("pointermove", action);
    } else if (action.type === "pointerup") {
      dispatchPointer("pointerup", action);
    } else if (action.type === "pointercancel") {
      dispatchPointer("pointercancel", action);
    } else if (action.type === "lostpointercapture") {
      dispatchPointer("lostpointercapture", action);
    } else if (action.type === "keydown") {
      for (let i = 0; i < Number(action.times || 1); i += 1) {
        dispatchKey(action);
      }
    } else if (action.type === "click") {
      lookup(action).dispatchEvent(
        new dom.window.MouseEvent("click", { bubbles: true, cancelable: true })
      );
    } else if (action.type === "viewport") {
      setViewportWidth(dom.window, Number(action.width));
    } else if (action.type === "resize") {
      dom.window.dispatchEvent(new dom.window.Event("resize"));
    } else if (action.type === "wait") {
      await new Promise((resolve) => setTimeout(resolve, Number(action.ms || 0)));
    } else if (action.type === "capture") {
      results.snapshots[action.name] = captureState();
    } else {
      throw new Error("Unknown action type: " + action.type);
    }
    await Promise.resolve();
  }

  results.final = captureState();
  results.jsErrors = errors;
  process.stdout.write(JSON.stringify(results));
})().catch((error) => {
  process.stderr.write(String(error && error.stack ? error.stack : error));
  process.exit(1);
});
"""


def _run_jsdom_scenario(tmp_path: Path, running_node: str, scenario: dict) -> dict:
    jsdom_root = _find_jsdom_root()
    if jsdom_root is None:
        pytest.skip("jsdom not installed locally; DOM-level sidebar test skipped")

    driver_path = tmp_path / "sidebar_resize_driver.js"
    driver_path.write_text(_JSDOM_DRIVER, encoding="utf-8")

    scenario_path = tmp_path / "sidebar_resize_scenario.json"
    scenario_path.write_text(
        json.dumps({"base_url": running_node, **scenario}),
        encoding="utf-8",
    )

    result = subprocess.run(
        ["node", str(driver_path), jsdom_root, str(scenario_path)],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, (
        "sidebar resize jsdom driver failed.\n"
        f"stdout={result.stdout}\n"
        f"stderr={result.stderr}"
    )
    return json.loads(result.stdout)


@NODE_UNAVAILABLE
def test_sidebar_resize_drag_clamps_width_and_updates_aria(
    tmp_path: Path, running_node: str
) -> None:
    data = _run_jsdom_scenario(
        tmp_path,
        running_node,
        {
            "initial_inner_width": 1024,
            "actions": [
                {"type": "capture", "name": "initial"},
                {
                    "type": "pointerdown",
                    "id": "sidebar-resize-handle",
                    "clientX": 340,
                    "pointerId": 1,
                },
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 900,
                    "pointerId": 1,
                },
                {"type": "capture", "name": "after_max"},
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": -500,
                    "pointerId": 1,
                },
                {"type": "capture", "name": "after_min"},
                {
                    "type": "pointerup",
                    "id": "sidebar-resize-handle",
                    "clientX": -500,
                    "pointerId": 1,
                    "buttons": 0,
                },
            ],
        },
    )

    initial = data["snapshots"]["initial"]
    after_max = data["snapshots"]["after_max"]
    after_min = data["snapshots"]["after_min"]

    assert data["pageStatus"] == 200
    assert data["jsErrors"] == []
    assert initial["handleAriaValueNow"] == "340"
    assert after_max["renderedWidth"] == "480px"
    assert after_max["handleAriaValueNow"] == "480"
    assert after_min["renderedWidth"] == "220px"
    assert after_min["handleAriaValueNow"] == "220"


@NODE_UNAVAILABLE
def test_sidebar_resize_keyboard_arrows_step_and_clamp(
    tmp_path: Path, running_node: str
) -> None:
    data = _run_jsdom_scenario(
        tmp_path,
        running_node,
        {
            "initial_inner_width": 1024,
            "actions": [
                {"type": "keydown", "id": "sidebar-resize-handle", "key": "ArrowRight"},
                {"type": "capture", "name": "after_one_right"},
                {
                    "type": "keydown",
                    "id": "sidebar-resize-handle",
                    "key": "ArrowRight",
                    "times": 40,
                },
                {"type": "capture", "name": "after_right_bound"},
                {
                    "type": "keydown",
                    "id": "sidebar-resize-handle",
                    "key": "ArrowLeft",
                    "times": 40,
                },
                {"type": "capture", "name": "after_left_bound"},
            ],
        },
    )

    assert data["jsErrors"] == []
    assert data["snapshots"]["after_one_right"]["renderedWidth"] == "350px"
    assert data["snapshots"]["after_right_bound"]["renderedWidth"] == "480px"
    assert data["snapshots"]["after_right_bound"]["handleAriaValueNow"] == "480"
    assert data["snapshots"]["after_left_bound"]["renderedWidth"] == "220px"
    assert data["snapshots"]["after_left_bound"]["handleAriaValueNow"] == "220"


@NODE_UNAVAILABLE
def test_sidebar_resize_width_survives_collapse_and_reopen(
    tmp_path: Path, running_node: str
) -> None:
    data = _run_jsdom_scenario(
        tmp_path,
        running_node,
        {
            "initial_inner_width": 1024,
            "actions": [
                {
                    "type": "pointerdown",
                    "id": "sidebar-resize-handle",
                    "clientX": 340,
                    "pointerId": 1,
                },
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 420,
                    "pointerId": 1,
                },
                {
                    "type": "pointerup",
                    "id": "sidebar-resize-handle",
                    "clientX": 420,
                    "pointerId": 1,
                    "buttons": 0,
                },
                {"type": "capture", "name": "before_collapse"},
                {"type": "click", "id": "sidebar-collapse-btn"},
                {"type": "capture", "name": "collapsed"},
                {"type": "click", "id": "sidebar-expand-btn"},
                {"type": "capture", "name": "reopened"},
            ],
        },
    )

    before_collapse = data["snapshots"]["before_collapse"]
    collapsed = data["snapshots"]["collapsed"]
    reopened = data["snapshots"]["reopened"]

    assert data["jsErrors"] == []
    assert before_collapse["renderedWidth"] == "420px"
    assert collapsed["collapsed"] == "true"
    assert collapsed["renderedWidth"] == ""
    assert collapsed["handleHidden"] is True
    assert collapsed["expandHidden"] is False
    assert reopened["collapsed"] == "false"
    assert reopened["renderedWidth"] == "420px"
    assert reopened["handleAriaValueNow"] == "420"
    assert reopened["handleHidden"] is False


@NODE_UNAVAILABLE
def test_sidebar_resize_collapse_mid_active_drag_cleans_up_and_restores_width(
    tmp_path: Path, running_node: str
) -> None:
    data = _run_jsdom_scenario(
        tmp_path,
        running_node,
        {
            "initial_inner_width": 1024,
            "actions": [
                {
                    "type": "pointerdown",
                    "id": "sidebar-resize-handle",
                    "clientX": 340,
                    "pointerId": 7,
                },
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 420,
                    "pointerId": 7,
                },
                {"type": "capture", "name": "during_drag"},
                {"type": "click", "id": "sidebar-collapse-btn"},
                {"type": "capture", "name": "collapsed_mid_drag"},
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 500,
                    "pointerId": 7,
                },
                {"type": "capture", "name": "after_stray_move"},
                {"type": "click", "id": "sidebar-expand-btn"},
                {"type": "capture", "name": "reopened"},
                {
                    "type": "keydown",
                    "id": "sidebar-resize-handle",
                    "key": "ArrowRight",
                },
                {"type": "capture", "name": "after_reopen_key"},
            ],
        },
    )

    during_drag = data["snapshots"]["during_drag"]
    collapsed_mid_drag = data["snapshots"]["collapsed_mid_drag"]
    after_stray_move = data["snapshots"]["after_stray_move"]
    reopened = data["snapshots"]["reopened"]
    after_reopen_key = data["snapshots"]["after_reopen_key"]

    assert data["jsErrors"] == []
    assert during_drag["renderedWidth"] == "420px"
    assert during_drag["capturedPointers"] == [7]
    assert "sidebar-resizing" in during_drag["workspaceClassName"]
    assert "sidebar-resizing" in during_drag["bodyClassName"]

    assert collapsed_mid_drag["collapsed"] == "true"
    assert collapsed_mid_drag["renderedWidth"] == ""
    assert collapsed_mid_drag["effectiveWidth"] == 0
    assert collapsed_mid_drag["handleHidden"] is True
    assert collapsed_mid_drag["handleTabIndex"] == "-1"
    assert collapsed_mid_drag["handleAriaHidden"] == "true"
    assert collapsed_mid_drag["capturedPointers"] == []
    assert "sidebar-resizing" not in collapsed_mid_drag["workspaceClassName"]
    assert "sidebar-resizing" not in collapsed_mid_drag["bodyClassName"]

    assert after_stray_move["renderedWidth"] == ""
    assert after_stray_move["effectiveWidth"] == 0
    assert after_stray_move["capturedPointers"] == []

    assert reopened["collapsed"] == "false"
    assert reopened["renderedWidth"] == "420px"
    assert reopened["handleHidden"] is False
    assert reopened["handleAriaValueNow"] == "420"

    assert after_reopen_key["renderedWidth"] == "430px"
    assert after_reopen_key["handleAriaValueNow"] == "430"
    assert after_reopen_key["handleHidden"] is False


@NODE_UNAVAILABLE
def test_sidebar_resize_pointercancel_and_lostpointercapture_cleanup(
    tmp_path: Path, running_node: str
) -> None:
    data = _run_jsdom_scenario(
        tmp_path,
        running_node,
        {
            "initial_inner_width": 1024,
            "actions": [
                {
                    "type": "pointerdown",
                    "id": "sidebar-resize-handle",
                    "clientX": 340,
                    "pointerId": 1,
                },
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 400,
                    "pointerId": 1,
                },
                {
                    "type": "pointercancel",
                    "id": "sidebar-resize-handle",
                    "clientX": 400,
                    "pointerId": 1,
                },
                {"type": "capture", "name": "after_cancel"},
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 460,
                    "pointerId": 1,
                },
                {"type": "capture", "name": "after_cancel_stray_move"},
                {
                    "type": "pointerdown",
                    "id": "sidebar-resize-handle",
                    "clientX": 400,
                    "pointerId": 2,
                },
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 450,
                    "pointerId": 2,
                },
                {
                    "type": "lostpointercapture",
                    "id": "sidebar-resize-handle",
                    "clientX": 450,
                    "pointerId": 2,
                },
                {"type": "capture", "name": "after_lost_capture"},
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 500,
                    "pointerId": 2,
                },
                {"type": "capture", "name": "after_lost_stray_move"},
            ],
        },
    )

    after_cancel = data["snapshots"]["after_cancel"]
    after_cancel_stray_move = data["snapshots"]["after_cancel_stray_move"]
    after_lost_capture = data["snapshots"]["after_lost_capture"]
    after_lost_stray_move = data["snapshots"]["after_lost_stray_move"]

    assert data["jsErrors"] == []
    assert after_cancel["renderedWidth"] == "400px"
    assert after_cancel["capturedPointers"] == []
    assert after_cancel_stray_move["renderedWidth"] == "400px"
    assert after_lost_capture["renderedWidth"] == "450px"
    assert after_lost_capture["capturedPointers"] == []
    assert after_lost_stray_move["renderedWidth"] == "450px"


@NODE_UNAVAILABLE
def test_sidebar_resize_mobile_breakpoint_clears_rendered_width_and_restores_desktop_width(
    tmp_path: Path, running_node: str
) -> None:
    data = _run_jsdom_scenario(
        tmp_path,
        running_node,
        {
            "initial_inner_width": 1024,
            "actions": [
                {
                    "type": "pointerdown",
                    "id": "sidebar-resize-handle",
                    "clientX": 340,
                    "pointerId": 1,
                },
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 430,
                    "pointerId": 1,
                },
                {
                    "type": "pointerup",
                    "id": "sidebar-resize-handle",
                    "clientX": 430,
                    "pointerId": 1,
                    "buttons": 0,
                },
                {"type": "capture", "name": "desktop_before_mobile"},
                {"type": "viewport", "width": 720},
                {"type": "resize"},
                {"type": "capture", "name": "mobile"},
                {"type": "viewport", "width": 721},
                {"type": "resize"},
                {"type": "capture", "name": "desktop_after_mobile"},
            ],
        },
    )

    desktop_before_mobile = data["snapshots"]["desktop_before_mobile"]
    mobile = data["snapshots"]["mobile"]
    desktop_after_mobile = data["snapshots"]["desktop_after_mobile"]

    assert data["jsErrors"] == []
    assert desktop_before_mobile["renderedWidth"] == "430px"
    assert mobile["renderedWidth"] == ""
    assert mobile["handleHidden"] is True
    assert mobile["handleTabIndex"] == "-1"
    assert desktop_after_mobile["renderedWidth"] == "430px"
    assert desktop_after_mobile["handleHidden"] is False
    assert desktop_after_mobile["handleAriaValueNow"] == "430"


@NODE_UNAVAILABLE
def test_sidebar_resize_max_width_keeps_viewer_positive_on_small_desktop(
    tmp_path: Path, running_node: str
) -> None:
    data = _run_jsdom_scenario(
        tmp_path,
        running_node,
        {
            "initial_inner_width": 721,
            "workspace_width": 721,
            "actions": [
                {
                    "type": "pointerdown",
                    "id": "sidebar-resize-handle",
                    "clientX": 340,
                    "pointerId": 1,
                },
                {
                    "type": "pointermove",
                    "id": "sidebar-resize-handle",
                    "clientX": 900,
                    "pointerId": 1,
                },
                {
                    "type": "pointerup",
                    "id": "sidebar-resize-handle",
                    "clientX": 900,
                    "pointerId": 1,
                    "buttons": 0,
                },
                {"type": "capture", "name": "after_max"},
            ],
        },
    )

    after_max = data["snapshots"]["after_max"]
    assert data["jsErrors"] == []
    assert after_max["renderedWidth"] == "480px"
    assert after_max["handleAriaValueNow"] == "480"
    assert after_max["viewerWidth"] > 0
    assert after_max["viewerMinWidth"] in {"0", "0px"}
