"""vr_info.py - device facts + `doctor` for vita-remote (client side; parsers are pure and host-tested).

  sysinfo | storage | wifi | battery | modules   plugin commands (plugin/user/sysinfo.c), printed as-is
  doctor                                         PASS/WARN/FAIL checks with fix hints (read-only)
Privacy: the plugin never emits serial/PSN/account/MAC/SSID; parse_* additionally drops any key that is not
in a fixed whitelist, so a future plugin bug cannot leak one into the UI.
"""
import re

EXPECT_VERSION = "2.0"          # plugin version this client was written against (common.h PVR_VERSION)
KEYS = {
    "sysinfo": {"model", "model_code", "fw_user", "fw_user_raw", "fw_kernel", "enso", "taihen", "uptime_s", "plugin"},
    "wifi": {"link", "rssi_dbm", "signal_pct", "quality", "channel", "band", "ip", "gateway"},
    "battery": {"pct", "charging", "low", "time_min", "temp_c", "volt_mv", "cycles", "health_pct", "remain_mah", "full_mah"},
    "storage": {"ux0_card", "dev", "total", "free", "used_pct"},
}
VAL = re.compile(r"[\w.:/-]{1,40}", re.A)
ST_LOW_PCT = 90                  # storage used % that triggers a WARN
ST_FAIL_PCT = 98


def parse_kv(line, kind):
    """'tag a=b c=d' -> {a: b, c: d}; only whitelisted keys with plain values survive."""
    out = {}
    for t in line.split()[1:]:
        k, _, v = t.partition("=")
        if k in KEYS[kind] and VAL.fullmatch(v):
            out[k] = v
    return out


def parse_storage(text):
    """-> {'card': str, 'devs': [{dev,total,free,used_pct}]} from the multi-line `storage` reply."""
    card, devs = "unknown", []
    for ln in text.splitlines():
        if ln.startswith("storage"):
            card = parse_kv(ln, "storage").get("ux0_card", card)
        elif ln.startswith("dev="):
            d = parse_kv("x " + ln, "storage")
            if re.fullmatch(r"(?:ux0|ur0|imc0|uma0|xmc0|grw0):", d.get("dev", "")) and d.get("total", "").isdigit():
                devs.append(d)
    return {"card": card, "devs": devs}


def parse_modules(text):
    return [l[7:] for l in text.splitlines() if l.startswith("module=") and VAL.fullmatch(l[7:])]


def num(d, k, default=None):
    try:
        return int(d[k])
    except (KeyError, ValueError):
        return default


def human(n):
    n = float(n)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.1f} {u}" if u != "B" else f"{int(n)} B"
        n /= 1024


def latency(c, gw, count=5):
    """Gateway RTT through the plugin's own netping (TCP connect; RST counts). -> {avg_ms, loss_pct} or None."""
    if not re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", gw or ""):
        return None
    try:
        r = c.job(f"netping {gw} {count}", out=lambda *a, **k: None)
    except Exception:
        return None
    m = re.search(r"loss_pct=(\d+) rtt_us min=\d+ avg=(\d+)", r)
    return {"avg_ms": round(int(m.group(2)) / 1000, 1), "loss_pct": int(m.group(1))} if m else None


def gather(c, ping=True):
    """All device facts as plain dicts (each section None when the command failed)."""
    def t(line):
        try:
            return c.text(line)
        except Exception:
            return None

    si, wf, bt, st, md = t("sysinfo"), t("wifi"), t("battery"), t("storage"), t("modules")
    d = {"sysinfo": parse_kv(si, "sysinfo") if si and si.startswith("sysinfo") else None,
         "wifi": parse_kv(wf, "wifi") if wf and wf.startswith("wifi") else None,
         "battery": parse_kv(bt, "battery") if bt and bt.startswith("battery") else None,
         "storage": parse_storage(st) if st and st.startswith("storage") else None,
         "modules": parse_modules(md) if md and md.startswith("modules") else None}
    d["latency"] = latency(c, d["wifi"].get("gateway")) if ping and d["wifi"] else None
    return d


def fmt(c, cmd, out):
    out(c.text(cmd), end="")


# ------------------------------------------------------------------ doctor ----
P, W, F = "PASS", "WARN", "FAIL"


def check_facts(d):
    """Pure checks over gather() output -> [(status, name, msg, hint)]."""
    r = []
    si = d.get("sysinfo")
    if si is None:
        r.append((W, "sysinfo", "command unavailable", "plugin older than this client: deploy the current plugin"))
    else:
        v = si.get("plugin")
        r.append((P if v == EXPECT_VERSION else W, "plugin version", f"plugin {v}, client expects {EXPECT_VERSION}",
                  "deploy matching plugin (tools/deploy-plugin.sh) or update the client"))
        fu, fk = si.get("fw_user"), si.get("fw_kernel")
        if fk in (None, "n/a"):
            r.append((W, "firmware", f"user-land {fu} (may be spoofed), real kernel fw unknown, enso={si.get('enso')}",
                      "deploy the current kernel module (plusvita_remote_kernel.skprx) for `fwreal`"))
        else:
            r.append((P, "firmware", f"real (kernel) {fk}, user-land {fu}" + (" (spoofed by HENkaku)" if fu != fk else "")
                      + f", enso={si.get('enso')}", ""))
        if si.get("taihen") != "yes":
            r.append((F, "taiHEN config", "ur0:tai/config.txt not found", "reinstall HENkaku/taiHEN (Enso)"))
        up = num(si, "uptime_s")
        if up is not None and up < 120:
            r.append((W, "uptime", f"rebooted {up}s ago", "recent crash/reboot? run `crashes`"))
    w = d.get("wifi")
    if w is None:
        r.append((W, "wifi", "command unavailable", "Wi-Fi info needs SceNetCtl; retry after Wi-Fi is up"))
    else:
        pct, q = num(w, "signal_pct", -1), num(w, "quality", -1)
        if num(w, "link", 1) == 0:
            r.append((F, "wifi", "link down", "reconnect Wi-Fi on the Vita"))
        elif q == 0:
            r.append((F, "wifi", f"signal {pct}% (very poor)", "move closer to the router"))
        elif q == 1:
            r.append((W, "wifi", f"signal {pct}% (poor), ch {w.get('channel')}", "move closer; screen streaming will lag"))
        else:
            r.append((P, "wifi", f"signal {pct}%, ch {w.get('channel')} {w.get('band')} GHz", ""))
        lt = d.get("latency")
        if lt:
            bad = lt["loss_pct"] >= 20 or lt["avg_ms"] > 100
            r.append((F if lt["loss_pct"] >= 50 else W if bad else P, "gateway latency",
                      f"{lt['avg_ms']} ms, loss {lt['loss_pct']}%", "Wi-Fi Turbo max-performance profile; closer to router; 2.4 GHz congestion"
                      if bad else ""))
    s = d.get("storage")
    if s is None:
        r.append((W, "storage", "command unavailable", "plugin older than client"))
    else:
        for dev in s["devs"]:
            u = num(dev, "used_pct", -1)
            name = dev["dev"]
            if u >= ST_FAIL_PCT:
                r.append((F, f"storage {name}", f"{u}% used, {human(dev['free'])} free", "free space: remove apps/data"))
            elif u >= ST_LOW_PCT:
                r.append((W, f"storage {name}", f"{u}% used, {human(dev['free'])} free", "free space soon"))
            else:
                r.append((P, f"storage {name}", f"{u}% used, {human(dev['free'])} free", ""))
        if not s["devs"]:
            r.append((W, "storage", "no device answered", ""))
    b = d.get("battery")
    if b:
        pct, soh, chg = num(b, "pct", -1), num(b, "health_pct", -1), num(b, "charging", 0)
        r.append((W if 0 <= pct < 15 and not chg else P, "battery", f"{pct}%{' charging' if chg else ''}, "
                  f"{b.get('cycles')} cycles, {b.get('temp_c')} C", "charge it; the Vita drops Wi-Fi when it sleeps"))
        if 0 <= soh < 50:
            r.append((W, "battery health", f"{soh}%", "battery is worn"))
    return r


def check_files(config_text, listing, boot_log, dumps):
    """Pure checks over files read via FTP. listing = {'ux0data': [names], 'ur0data': [names]}."""
    import vr_tools
    r = []
    ent = vr_tools.parse_config(config_text) if config_text is not None else None
    if ent is None:
        r.append((F, "config.txt", "ur0:tai/config.txt unreadable", "check FTP; restore from backup/config.txt.pre-*"))
    else:
        for sec, name in (("KERNEL", "plusvita_remote_kernel.skprx"), ("main", "plusvita_remote.suprx")):
            hit = [e for e in ent if e["section"] == sec and e["path"].endswith("/" + name)]
            on = any(e["enabled"] for e in hit)
            r.append((P if on else F, f"config *{sec}", f"{name} {'enabled' if on else 'missing' if not hit else 'commented out'}",
                      f"add `*{sec}` + `ur0:tai/{name}` to ur0:tai/config.txt, reboot"))
    r.append((P if "enabled" in listing.get("ux0data", []) else F, "enabled file",
              "ux0:data/pvremote/enabled " + ("present" if "enabled" in listing.get("ux0data", []) else "missing"),
              "create ux0:data/pvremote/enabled (plugin is OFF without it)"))
    r.append((F if "disable" in listing.get("ur0data", []) or "disable" in listing.get("ux0data", []) else P, "disable file",
              "safe-mode file " + ("PRESENT (plugin idle)" if "disable" in listing.get("ur0data", []) + listing.get("ux0data", []) else "absent"),
              "delete ur0:data/pvremote/disable and ux0:data/pvremote/disable, reboot"))
    errs = [l.strip() for l in (boot_log or "").splitlines() if re.search(r"\b(err|fail|SAFE MODE|did not|unresolved)", l, re.I)]
    r.append((W if errs else P, "boot.log", f"{len(errs)} error line(s); last: {errs[-1][:90]}" if errs else "no errors",
              "read ux0:data/pvremote/boot.log + kernel.log" if errs else ""))
    r.append((W if dumps else P, "crash dumps", f"{len(dumps)} present" + (f", newest {dumps[0]}" if dumps else ""),
              "`crashes` / `crash <name>`; delete old psp2core-*.psp2dmp to clear" if dumps else ""))
    return r


def run_doctor(c, ftp_factory=None, out=print):
    """Live doctor. Returns the result list; prints one line per check."""
    import vr_tools
    res = []
    try:
        res.append((P if c.cmd("ping") == "pong" else F, "reachable + auth", f"{c.host} answered ping", ""))
    except Exception as e:
        res.append((F, "reachable + auth", str(e), "wake the Vita, check IP/token, `nc -zv <ip> 5555`"))
    info = {}
    try:
        info = dict(t.split("=", 1) for t in c.ok("info").split()[1:] if "=" in t)
        ks = int(info.get("kstatus", "0x0"), 16)
        res.append((F if ks & 1 else P, "kernel module", f"kstatus=0x{ks:x}" + (" SAFE MODE" if ks & 1 else ""),
                    "remove the disable file(s) and reboot"))
        res.append((P if info.get("ftp") is not None else W, "info", f"plugin {info.get('version')}, fw {info.get('fw')}", ""))
    except Exception as e:
        res.append((F, "kernel module", f"info failed: {e}", "plugin up but kernel module missing? check config.txt"))
    res += check_facts(gather(c))
    try:
        with (ftp_factory or vr_tools.VitaFtp)(c.ok, c.host, c.token) as ftp:
            def get(p):
                try:
                    return ftp.get(p).decode("utf-8", "replace")
                except Exception:
                    return None

            def names(p):
                try:
                    return ftp.names(p)
                except Exception:
                    return []
            listing = {"ux0data": names("/ux0:/data/pvremote"), "ur0data": names("/ur0:/data/pvremote")}
            dumps = sorted((n for n in names("/ux0:/data") if n.startswith("psp2core-")), reverse=True)
            res += check_files(get("/ur0:/tai/config.txt"), listing, get("/ux0:/data/pvremote/boot.log"), dumps)
    except Exception as e:
        res.append((W, "ftp", f"plugin FTP unusable: {e}", "`ftp on`; token = FTP password; VitaShell FTP :1337 as fallback"))
    for st, name, msg, hint in res:
        out(f"{st:4}  {name}: {msg}" + (f"\n        fix: {hint}" if hint and st != P else ""))
    out("doctor: " + ", ".join(f"{n} {k}" for k in (P, W, F) for n in [sum(1 for x in res if x[0] == k)]))
    return res


def run(c, cmd, rest, out=print):
    if cmd == "doctor":
        run_doctor(c, out=out)
    else:
        out(c.text(" ".join([cmd] + rest)), end="")


# ---------------------------------------------------------------- selftest ----
def selftest():
    si = parse_kv("sysinfo model=vita fw_user=3.73 serial=ABC123 fw_kernel=n/a plugin=2.0 ssid=My_Net", "sysinfo")
    assert si == {"model": "vita", "fw_user": "3.73", "fw_kernel": "n/a", "plugin": "2.0"}, si      # non-whitelisted dropped
    assert parse_kv("wifi signal_pct=60 mac=aa:bb ip=10.0.0.5 gateway=10.0.0.1", "wifi") == {"signal_pct": "60", "ip": "10.0.0.5", "gateway": "10.0.0.1"}
    s = parse_storage("storage ux0_card=sd2vita\ndev=ux0: total=1000 free=50 used_pct=95\ndev=evil: total=1 free=1 used_pct=1\ndev=ur0: total=10 free=9 used_pct=10\n")
    assert s["card"] == "sd2vita" and [x["dev"] for x in s["devs"]] == ["ux0:", "ur0:"]
    assert parse_modules("modules count=2\nmodule=SceShell\nmodule=bad name\n") == ["SceShell"]
    d = {"sysinfo": {"plugin": "2.0", "fw_user": "3.73", "fw_kernel": "n/a", "enso": "yes", "taihen": "yes", "uptime_s": "50"},
         "wifi": {"link": "1", "signal_pct": "20", "quality": "0", "channel": "6", "band": "2.4", "gateway": "10.0.0.1"},
         "latency": {"avg_ms": 120.0, "loss_pct": 0},
         "storage": s, "battery": {"pct": "10", "charging": "0", "cycles": "300", "temp_c": "30.00", "health_pct": "40"}}
    r = {n: st for st, n, *_ in check_facts(d)}
    assert r["firmware"] == W
    d["sysinfo"]["fw_kernel"] = "3.65"
    fwm = [m for st, n, m, _ in check_facts(d) if n == "firmware"]
    d["sysinfo"]["fw_kernel"] = "n/a"
    assert fwm == ["real (kernel) 3.65, user-land 3.73 (spoofed by HENkaku), enso=yes"], fwm
    assert r["wifi"] == F and r["gateway latency"] == W and r["storage ux0:"] == W and r["storage ur0:"] == P
    assert r["battery"] == W and r["battery health"] == W and r["uptime"] == W and r["plugin version"] == P
    cfg = "*KERNEL\nur0:tai/plusvita_remote_kernel.skprx\n*main\n#ur0:tai/plusvita_remote.suprx\n"
    f = {n: st for st, n, *_ in check_files(cfg, {"ux0data": ["enabled"], "ur0data": ["disable"]}, "ok\nuser: SAFE MODE\n", ["psp2core-x.psp2dmp"])}
    assert f["config *KERNEL"] == P and f["config *main"] == F and f["enabled file"] == P and f["disable file"] == F
    assert f["boot.log"] == W and f["crash dumps"] == W
    f = {n: st for st, n, *_ in check_files(None, {}, "", [])}
    assert f["config.txt"] == F and f["enabled file"] == F and f["disable file"] == P and f["boot.log"] == P
    assert human(1536) == "1.5 KB" and human(5 * 1024 ** 3) == "5.0 GB"
    print("vr_info selftest OK")


if __name__ == "__main__":
    selftest()
