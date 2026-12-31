// Run with node --test tests/builder_submission.cjs
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const script = fs.readFileSync(require.resolve("../src/open_carrier_portal/interactions.js"), "utf8");

for (const trigger of ["button", "drag"]) {
  test(trigger + " submits to the route handler despite a field named action", () => {
    const events = {};
    const location = new URL("http://localhost/admin/manage");
    const document = {
      baseURI: location.href,
      querySelector: q => q.includes("page-id") ? {content: "connector.admin-manage"} : null,
      addEventListener: (name, handler) => { events[name] = handler; }
    };
    vm.runInNewContext(script, {
      window: {fetch() {}}, document, location, URL, crypto: require("node:crypto").webcrypto,
      Element: class {}, MutationObserver: class { observe() {} }, setTimeout
    });
    const attrs = {action: "/admin/platform-route", method: "post"};
    const control = {id: "builder", dataset: {actionId: "test"}};
    const target = {
      ...control, action: {toString: () => "[object HTMLInputElement]"},
      getAttribute: k => attrs[k], setAttribute: (k, v) => { attrs[k] = v; }
    };
    const submitter = trigger === "button"
      ? {...control, getAttribute: () => null, hasAttribute: () => false} : null;
    events.submit({target, submitter});
    const url = new URL(attrs.action);
    assert.equal(url.pathname, "/admin/platform-route");
    assert.equal(url.searchParams.get("__ocp_action"), "test");
  });
}
