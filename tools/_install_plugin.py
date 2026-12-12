import json, urllib.request, urllib.error

BASE = "http://127.0.0.1:48916"


def req(path, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=25) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


t = json.loads(req("/security/csrf-token")[1])["csrf_token"]
H = {"X-CSRF-Token": t}
print("now packages:", req("/plugin-cli/packages")[1][:300])

for pkg in ["startmenu_dock.zip", "./startmenu_dock.zip",
            r"C:\Users\pc\AppData\Local\N.E.K.O\.neko-plugin-packages\startmenu_dock.zip"]:
    print(f"-- inspect {pkg}")
    print("   ", req("/plugin-cli/inspect", "POST", {"package": pkg}, H))

for pkg in ["startmenu_dock.zip", r"C:\Users\pc\AppData\Local\N.E.K.O\.neko-plugin-packages\startmenu_dock.zip"]:
    print(f"-- install {pkg}")
    print("   ", req("/plugin-cli/install", "POST", {"package": pkg}, H))
