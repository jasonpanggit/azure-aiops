const assert = require("node:assert/strict");
const { test } = require("node:test");
const { loadConfig } = require("./remediation_e2e_live");

const settings = {
  AIOPS_WEB_URL: "https://workbench.example.test",
  NEXT_PUBLIC_ENTRA_TENANT_ID: "current-tenant",
  NEXT_PUBLIC_ENTRA_CLIENT_ID: "workbench-client",
  NEXT_PUBLIC_ENTRA_API_SCOPE: "api://api-client/access_as_user",
};

test("live remediation configuration uses explicit target and API scope", () => {
  assert.deepEqual(loadConfig(settings), {
    webUrl: "https://workbench.example.test/remediation",
    tenantId: "current-tenant",
    clientId: "workbench-client",
    target: "api://api-client/access_as_user",
    apiScope: "api://api-client/.default",
  });
});

for (const name of Object.keys(settings)) {
  test(`live remediation configuration requires ${name}`, () => {
    assert.throws(() => loadConfig({ ...settings, [name]: " " }), new RegExp(name));
  });
}

test("live remediation configuration rejects invalid targets and scopes", () => {
  assert.throws(
    () => loadConfig({ ...settings, AIOPS_WEB_URL: "file:///tmp/test" }),
    /AIOPS_WEB_URL/,
  );
  assert.throws(
    () => loadConfig({ ...settings, AIOPS_WEB_URL: "https://user:password@example.test" }),
    /AIOPS_WEB_URL/,
  );
  for (const scope of ["not-a-url", "api://api-client/", "api://api-client/read?query=1"]) {
    assert.throws(
      () => loadConfig({ ...settings, NEXT_PUBLIC_ENTRA_API_SCOPE: scope }),
      /NEXT_PUBLIC_ENTRA_API_SCOPE/,
    );
  }
});
