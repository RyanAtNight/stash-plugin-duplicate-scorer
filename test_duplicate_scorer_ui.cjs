const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const { test } = require("node:test");

// Exercise the actual page callbacks with isolated React hooks and Stash responses.
function pageHarness(options = {}) {
  let Page;
  let hooks = [];
  let cursor = 0;
  let effects = [];
  let cleanup;
  let tree;
  let timerId = 0;
  let report = options.report || { groups: [], weights: {}, timestamp: "2026-01-01", total_groups: 0 };
  let requestId;
  let status = options.status || "FINISHED";
  const timers = new Map();
  const requests = [];
  const patches = [];
  const patchCallbacks = {};
  const routes = {};
  let reportFetches = 0;
  const React = {
    Children: { toArray: children => children == null ? [] : Array.isArray(children) ? children : [children] },
    createElement: (type, props, ...children) => ({ type, props: props || {}, children }),
    useState(initial) {
      const index = cursor++;
      if (!(index in hooks)) hooks[index] = initial;
      return [hooks[index], value => { hooks[index] = typeof value === "function" ? value(hooks[index]) : value; }];
    },
    useRef(initial) {
      const index = cursor++;
      if (!(index in hooks)) hooks[index] = { current: initial };
      return hooks[index];
    },
    useEffect(effect) {
      const index = cursor++;
      if (!(index in hooks)) { hooks[index] = true; effects.push(effect); }
    },
  };
  const context = {
    PluginApi: { React, components: { Setting: "Setting" }, libraries: { ReactRouterDOM: { Redirect: "Redirect", NavLink: "NavLink" } }, register: { route: (path, component) => { routes[path] = component; if (path === "/duplicate-scorer") Page = component; } }, patch: { before: (name, callback) => { patches.push(name); patchCallbacks[name] = callback; } } },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: { querySelectorAll: () => [], body: {} },
    window: { addEventListener() {}, location: { href: "http://localhost:9999/plugin/DuplicateScorer" } },
    URL,
    MutationObserver: class { observe() {} },
    AbortController,
    setTimeout(fn, delay) { timers.set(++timerId, { fn, delay }); return timerId; },
    clearTimeout(id) { timers.delete(id); },
    fetch: async (url, init) => {
      if (url.startsWith("/plugin/")) {
        if (options.reportPending && reportFetches++ === 0) return new Promise(() => {});
        if (options.reportError && requestId) throw new Error("Report unavailable");
        return { ok: true, json: async () => report };
      }
      const body = JSON.parse(init.body);
      requests.push(body);
      if (body.query.includes("mutation")) {
        if (options.startError) return { ok: true, json: async () => ({ errors: [{ message: "Cannot start" }] }) };
        requestId = body.variables.args.request_id;
        if (!options.staleReport) report = { ...report, request_id: requestId, total_groups: 0, groups: [] };
        return { ok: true, json: async () => ({ data: { runPluginTask: "123" } }) };
      }
      if (options.pollError) throw new Error("Connection lost");
      return { ok: true, json: async () => ({ data: { findJob: status === "MISSING" ? null : { status, progress: 1, error: status === "FAILED" ? "Backend failed" : null } } }) };
    },
  };
  const source = fs.readFileSync(__dirname + "/DuplicateScorer.js", "utf8")
    .replace("  function GroupTitleLink(props) {", "  globalThis.testCoverURL = coverImageURL;\n  function GroupTitleLink(props) {");
  vm.runInNewContext(source, context);
  function render() { cursor = 0; tree = Page(); return tree; }
  function walk(node, predicate) {
    if (!node || typeof node !== "object") return undefined;
    if (predicate(node)) return node;
    for (const child of (Array.isArray(node) ? node : node.children || [])) {
      const found = walk(child, predicate);
      if (found) return found;
    }
  }
  async function settle() { await new Promise(resolve => setImmediate(resolve)); render(); }
  return {
    requests, patches, patchCallbacks, options, routes,
    coverURL: cover => context.testCoverURL(cover),
    async selectMethod(value) {
      const select = walk(tree, node => node.type === "select" && node.props["aria-label"] === "Dry run matching method");
      select.props.onChange({ target: { value } });
      await settle();
    },
    mountWithoutSettling() { render(); effects.splice(0).forEach(effect => { cleanup = effect(); }); render(); },
    async mount() { render(); effects.splice(0).forEach(effect => { cleanup = effect(); }); await settle(); },
    unmount() { cleanup(); hooks = []; },
    async click(label) {
      const button = walk(tree, node => node.type === "button" && node.children.includes(label));
      assert.ok(button, "Missing button " + label);
      assert.ok(!button.props.disabled, "Disabled button " + label);
      button.props.onClick();
      await settle();
    },
    disabled(label) { return !!walk(tree, node => node.type === "button" && node.children.includes(label)).props.disabled; },
    text() { return JSON.stringify(tree); },
    setStatus(value) { status = value; },
    async tick() {
      const next = [...timers].sort((a, b) => a[1].delay - b[1].delay)[0];
      assert.ok(next, "Expected polling timer");
      timers.delete(next[0]);
      next[1].fn();
      await settle();
    },
  };
}

test("finished job loads its report without navigating away", async () => {
  const page = pageHarness();
  await page.mount();
  await page.click("Dry Run");
  assert.equal(page.disabled("Dry Run"), false);
  assert.match(page.text(), /No duplicate groups found/);
  assert.equal(page.requests[0].variables.args.mode, "dry_run");
});

for (const [label, mode] of [["Scan (phash)", "scan_phash"], ["Scan (metadata)", "scan_metadata"]]) {
  test(label + " waits for tagging then loads the completed report", async () => {
    const page = pageHarness({ status: "RUNNING" });
    await page.mount();
    await page.click(label);
    assert.equal(page.requests[0].variables.args.mode, mode);
    assert.match(page.text(), /Finishing tag updates/);
    assert.doesNotMatch(page.text(), /100%/);
    assert.equal(page.disabled(label), true);
    await page.tick();
    assert.equal(page.disabled(label), true);
    page.setStatus("FINISHED");
    await page.tick();
    assert.equal(page.disabled(label), false);
    assert.match(page.text(), /No duplicate groups found/);
    assert.equal(page.requests.filter(request => request.query.includes("mutation")).length, 1);
  });
}

test("task submission errors restore controls and show an error", async () => {
  const page = pageHarness({ startError: true });
  await page.mount();
  await page.click("Dry Run");
  assert.match(page.text(), /Cannot start/);
  assert.equal(page.disabled("Dry Run"), false);
});

for (const status of ["FAILED", "CANCELLED"]) {
  test(status + " tasks stop the running indicator", async () => {
    const page = pageHarness({ status });
    await page.mount();
    await page.click("Dry Run");
    assert.match(page.text(), status === "FAILED" ? /Backend failed/ : /cancelled/);
    assert.equal(page.disabled("Dry Run"), false);
  });
}

test("a lost connection can be retried without launching another job", async () => {
  const page = pageHarness({ pollError: true });
  await page.mount();
  await page.click("Dry Run");
  await page.tick();
  await page.tick();
  assert.match(page.text(), /Check task again/);
  assert.equal(page.disabled("Dry Run"), true);
  page.options.pollError = false;
  await page.click("Check task again");
  assert.equal(page.disabled("Dry Run"), false);
  assert.equal(page.requests.filter(request => request.query.includes("mutation")).length, 1);
});

test("report download failures stop retrying and offer recovery", async () => {
  const page = pageHarness({ reportError: true });
  await page.mount();
  await page.click("Dry Run");
  await page.tick();
  await page.tick();
  assert.match(page.text(), /Check task again/);
});

test("an older report is never treated as the completed task's report", async () => {
  const page = pageHarness({ staleReport: true });
  await page.mount();
  await page.click("Dry Run");
  for (let i = 0; i < 4; i++) await page.tick();
  assert.match(page.text(), /ended without a new report/);
  assert.equal(page.disabled("Dry Run"), false);
});

test("leaving and returning resumes the job instead of starting another", async () => {
  const page = pageHarness({ status: "RUNNING" });
  await page.mount();
  await page.click("Dry Run");
  page.unmount();
  page.setStatus("FINISHED");
  await page.mount();
  assert.equal(page.disabled("Dry Run"), false);
  assert.equal(page.requests.filter(request => request.query.includes("mutation")).length, 1);
});

test("navigation adds one main navigation entry and no Tools entry", () => {
  assert.deepEqual(pageHarness().patches, ["MainNavBar.UtilityItems", "SettingGroup"]);
});

test("View Results is rendered inside the DuplicateScorer task group's children", () => {
  const page = pageHarness();
  const children = [{ type: "Setting", props: { heading: "Dry Run Report" } }];
  const props = { settingProps: { heading: "DuplicateScorer" }, collapsible: true, children };
  const result = page.patchCallbacks.SettingGroup(props)[0];
  assert.equal(result.collapsible, true);
  assert.equal(result.children.children[0], children);
  const row = result.children.children[1];
  assert.equal(row.type, "Setting");
  assert.equal(row.children[0].type, "button");
  assert.deepEqual(Array.from(row.children[0].children), ["View Results"]);
  assert.equal(props.children, children);
});

test("other task groups and DuplicateScorer settings are not modified", () => {
  const patch = pageHarness().patchCallbacks.SettingGroup;
  for (const props of [
    { settingProps: { heading: "AnotherPlugin" }, children: [{ props: { heading: "Dry Run Report" } }] },
    { settingProps: { heading: "DuplicateScorer" }, children: [{ props: { heading: "Weight: Codec" } }] },
    { children: [] },
  ]) assert.equal(patch(props)[0], props);
});

test("cover requests use the page origin instead of the backend loopback host", () => {
  const page = pageHarness();
  assert.equal(page.coverURL({ url: "http://127.0.0.1:9999/scene/33508/screenshot?t=1789014919" }),
    "/scene/33508/screenshot?t=1789014919");
  assert.equal(page.coverURL({ url: "http://some-other-stash-host:9999/scene/12/screenshot?t=42" }),
    "/scene/12/screenshot?t=42");
});

test("relative cover paths and missing covers remain supported", () => {
  const page = pageHarness();
  assert.equal(page.coverURL({ url: "/scene/12/screenshot?t=42" }), "/scene/12/screenshot?t=42");
  assert.equal(page.coverURL(null), null);
  assert.equal(page.coverURL({ url: null }), null);
});

test("metadata preview starts the metadata dry run without tagging", async () => {
  const page = pageHarness();
  await page.mount();
  await page.selectMethod("metadata");
  await page.click("Dry Run");
  assert.equal(page.requests[0].variables.args.mode, "dry_run_metadata");
  assert.equal(page.requests[0].variables.task_name, "Dry Run Report (metadata)");
});

test("the page waits for the saved report instead of saying there are no results", () => {
  const page = pageHarness({ reportPending: true });
  page.mountWithoutSettling();
  assert.match(page.text(), /Loading the last saved report/);
  assert.doesNotMatch(page.text(), /No results yet/);
});

test("an earlier saved report is labelled with its age until a new run replaces it", async () => {
  const page = pageHarness({ report: { groups: [], weights: {}, timestamp: "2026-01-01T00:00:00Z", total_groups: 0, request_id: "old-run" } });
  await page.mount();
  assert.match(page.text(), /Saved report from an earlier run \(\d+ days ago\)/);
  await page.click("Dry Run");
  assert.match(page.text(), /New report from the run you just started/);
  assert.doesNotMatch(page.text(), /Saved report from an earlier run/);
});

test("the page has an address that survives a reload, and the old one redirects", () => {
  const page = pageHarness();
  assert.ok(page.routes["/duplicate-scorer"]);
  const redirect = page.routes["/plugin/DuplicateScorer"]();
  assert.equal(redirect.type, "Redirect");
  assert.equal(redirect.props.to, "/duplicate-scorer");
  const nav = page.patchCallbacks["MainNavBar.UtilityItems"]({ children: [] })[0];
  assert.equal(nav.children.children[1].props.to, "/duplicate-scorer");
});
