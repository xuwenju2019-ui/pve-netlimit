import hashlib
import json
import logging
import os
import re
import sys
import socket
import subprocess
from pathlib import Path

STATE = Path("/var/lib/pve-netlimit/policies.json")
SOCKET = "/run/pve-netlimit/agent.sock"
ROOT = "d100:"
PREF = "47123"
MAX_RATE = 100000
LOG = logging.getLogger("pve-netlimit")


class Conflict(RuntimeError):
    pass


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"{args[0]} 退出码 {result.returncode}")
    return result.stdout


def tc(*args):
    return command("/usr/sbin/tc", *args)


def ip(*args):
    return command("/usr/sbin/ip", *args)


def jtc(*args):
    return json.loads(tc("-j", *args))


def limits(value):
    if not isinstance(value, dict) or set(value) != {"upload", "download"}:
        raise ValueError("需要上传和下载限额")
    for rate in value.values():
        if rate is not None and (type(rate) is not int or not 1 <= rate <= MAX_RATE):
            raise ValueError("限额应为 1–100000 Mbps 的整数，留空表示不限速")
    return value


def save(policies):
    tmp = STATE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(policies, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(STATE)


def inventory():
    guests = json.loads(command(
        "/usr/bin/pvesh", "get", f"/nodes/{socket.gethostname().split('.')[0]}/qemu",
        "--output-format", "json",
    ))
    rows = {}
    try:
        bridges = json.loads(command("/usr/sbin/bridge", "-j", "link", "show"))
    except RuntimeError:
        bridges = []
    masters = {port["ifname"]: port["master"] for port in bridges if port.get("master")}
    for guest in guests:
        vmid = int(guest["vmid"])
        config = command("/usr/sbin/qm", "config", str(vmid), "--current", "1")
        for line in config.splitlines():
            match = re.fullmatch(r"net(\d+): (.+)", line)
            if not match:
                continue
            index, details = match.groups()
            settings = dict(item.split("=", 1) for item in details.split(",") if "=" in item)
            tap = f"tap{vmid}i{index}"
            bridge = settings.get("bridge", "")
            current_master = masters.get(tap)
            if current_master == f"fwbr{vmid}i{index}":
                current_master = masters.get(f"fwpr{vmid}p{index}")
            path = Path("/sys/class/net") / tap
            try:
                tap_type = int((path / "tun_flags").read_text().strip(), 0)
                ifindex = int((path / "ifindex").read_text()) if tap_type & 2 else None
            except (OSError, ValueError):
                ifindex = None
            rows[f"{vmid}/net{index}"] = {
                "vmid": vmid, "name": guest.get("name", ""), "nic": f"net{index}",
                "tap": tap, "bridge": bridge, "running": guest.get("status") == "running",
                "supported": bool(bridge) and (Path("/sys/class/net") / bridge / "bridge").is_dir()
                and (ifindex is None or current_master == bridge),
                "ifindex": ifindex,
                "native": float(settings.get("rate", 0)) > 0,
                "mac": details.split(",", 1)[0].split("=", 1)[-1].upper(),
            }
    return rows


def ifb_name(key):
    return "pnl" + hashlib.sha256(key.encode()).hexdigest()[:10]


def own_ifb(key):
    name = ifb_name(key)
    path = Path("/sys/class/net") / name
    if not path.exists():
        return False
    links = json.loads(ip("-d", "-j", "link", "show", "dev", name))
    if not links or links[0].get("linkinfo", {}).get("info_kind") != "ifb" or (
        path / "ifalias"
    ).read_text().strip() != f"pve-netlimit:{key}":
        raise Conflict("IFB 接口已有其他用途")
    return True


def shape(device, rate, exists):
    # Permit a bounded initial burst and enough bytes for a large offloaded frame.
    burst = max(65536, rate * 1250)
    tc("qdisc", "replace" if exists else "add", "dev", device, "root", "handle", ROOT,
       "tbf", "rate", f"{rate}mbit", "burst", str(burst), "latency", "50ms")


def default_root(qdisc):
    return qdisc.get("handle") == "0:" and qdisc.get("kind") in {
        "noqueue", "pfifo_fast", "fq_codel", "fq",
    }


def inspect(tap, key):
    qdiscs = jtc("qdisc", "show", "dev", tap)
    roots = [q for q in qdiscs if q.get("root")]
    if len(roots) > 1 or any(
        not (q["kind"] == "tbf" and q["handle"] == ROOT)
        and not default_root(q) for q in roots
    ):
        raise Conflict("网卡出口已有其他流控规则")
    down = next((q for q in roots if q["kind"] == "tbf" and q["handle"] == ROOT), None)
    ingress = [q for q in qdiscs if q["kind"] in {"ingress", "clsact"}]
    up = False
    if ingress:
        filters = jtc("filter", "show", "dev", tap, "parent", "ffff:")
        rules = [f for f in filters if "options" in f]
        if len(ingress) != 1 or ingress[0]["kind"] != "ingress" or len(rules) != 1:
            raise Conflict("网卡入口已有其他流控规则")
        rule = rules[0]
        actions = rule["options"].get("actions", [])
        if str(rule.get("pref")) != PREF or rule.get("kind") != "matchall" or (
            len(actions) != 1 or actions[0].get("kind") != "mirred"
            or actions[0].get("to_dev") != ifb_name(key)
            or actions[0].get("mirred_action") != "redirect"
            or actions[0].get("direction") != "egress"
        ):
            raise Conflict("网卡入口已有其他流控规则")
        up = True
    return down, up


def rate_matches(qdisc, rate):
    return qdisc is not None and qdisc.get("options", {}).get("rate") == rate * 125000


def apply(key, row, desired):
    tap = row["tap"]
    name = ifb_name(key)
    down, up = inspect(tap, key)
    has_ifb = own_ifb(key)
    if up and not has_ifb:
        raise Conflict("上传规则的 IFB 接口缺失")
    ifb_queue = None
    if has_ifb:
        roots = [q for q in jtc("qdisc", "show", "dev", name) if q.get("root")]
        if any(not default_root(q)
               and (q["kind"], q["handle"]) != ("tbf", ROOT) for q in roots):
            raise Conflict("IFB 出口已有其他流控规则")
        ifb_queue = next((q for q in roots if (q["kind"], q["handle"]) == ("tbf", ROOT)), None)
    if desired["download"] is not None and not rate_matches(down, desired["download"]):
        shape(tap, desired["download"], down is not None)
    if desired["upload"] is not None:
        if not has_ifb:
            ip("link", "add", "dev", name, "alias", f"pve-netlimit:{key}", "type", "ifb")
        # If a previous attempt stopped after creation, bring the IFB up again.
        if not up:
            ip("link", "set", "dev", name, "up")
        if not rate_matches(ifb_queue, desired["upload"]):
            shape(name, desired["upload"], ifb_queue is not None)
        if not up:
            tc("qdisc", "add", "dev", tap, "handle", "ffff:", "ingress")
            try:
                tc("filter", "add", "dev", tap, "parent", "ffff:", "protocol", "all",
                   "pref", PREF, "matchall", "action", "mirred", "egress", "redirect", "dev", name)
            except Exception:
                tc("qdisc", "del", "dev", tap, "ingress")
                raise
    else:
        if up:
            tc("qdisc", "del", "dev", tap, "ingress")
        if has_ifb:
            ip("link", "del", "dev", name)
    if desired["download"] is None and down:
        tc("qdisc", "del", "dev", tap, "root", "handle", ROOT)
    stored_download, stored_upload = inspect(tap, key)
    if (stored_download is not None) != (desired["download"] is not None) or (
        stored_download and not rate_matches(stored_download, desired["download"])
    ):
        raise RuntimeError("下载限额回读与预期不符")
    if stored_upload != (desired["upload"] is not None) or (stored_upload and not any(
        q.get("root") and (q["kind"], q["handle"]) == ("tbf", ROOT)
        and rate_matches(q, desired["upload"]) for q in jtc("qdisc", "show", "dev", name)
    )):
        raise RuntimeError("上传限额回读与预期不符")


class Controller:
    def __init__(self):
        self.policies = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
        self.rows = []
        self.error = None

    def refresh(self):
        try:
            found = inventory()
            self.error = None
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            self.error = f"无法读取 PVE 网卡清单：{exc}"
            return
        rows = []
        for key, row in found.items():
            policy = self.policies.get(key)
            active = policy and policy["mac"] == row["mac"]
            desired = policy["limits"] if active else {"upload": None, "download": None}
            row.update(key=key, **desired)
            if policy and not active:
                row["status"] = "网卡已更换"
            elif row["native"]:
                row["status"] = "PVE 原生限速"
            elif not row["supported"]:
                row["status"] = "暂不支持"
            elif not active:
                row["status"] = "不限速"
            elif not row["running"] or row["ifindex"] is None:
                if not Path("/sys/class/net", row["tap"]).exists():
                    try:
                        if own_ifb(key):
                            ip("link", "del", "dev", ifb_name(key))
                    except (Conflict, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                        row["detail"] = str(exc)
                row["status"] = "等待网卡"
            else:
                try:
                    apply(key, row, desired)
                    row["status"] = "已生效" if any(desired.values()) else "不限速"
                except (Conflict, RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    row["status"] = "规则冲突" if isinstance(exc, Conflict) else "应用失败"
                    row["detail"] = str(exc)
            rows.append(row)
        for key, policy in self.policies.items():
            tap = "tap" + key.replace("/net", "i")
            if key not in found and not Path("/sys/class/net", tap).exists():
                try:
                    if own_ifb(key):
                        ip("link", "del", "dev", ifb_name(key))
                except (Conflict, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                    LOG.warning("清理 %s 失败：%s", key, exc)
        self.rows = sorted(rows, key=lambda row: (row["vmid"], int(row["nic"][3:])))

    def request(self, request):
        action = request.get("action")
        if action == "list":
            return {"rows": self.rows, "error": self.error}
        if action != "save":
            raise ValueError("未知操作")
        key, mac, desired = request.get("key"), request.get("mac"), limits(request.get("limits"))
        self.refresh()
        if self.error:
            raise ValueError(self.error)
        row = next((item for item in self.rows if item["key"] == key), None)
        if row is None or row["mac"] != mac:
            raise ValueError("网卡已发生变化，请刷新清单")
        if row["native"] or not row["supported"]:
            raise ValueError("网卡不支持接管，或仍配置了 PVE 原生限速")
        if row["ifindex"] is not None:
            inspect(row["tap"], key)
            own_ifb(key)
        updated = dict(self.policies)
        updated[key] = {"mac": mac, "limits": desired}
        save(updated)
        self.policies = updated
        self.refresh()
        return {"rows": self.rows, "error": self.error}


def serve():
    import time

    logging.basicConfig(level=logging.INFO)
    controller = Controller()
    Path(SOCKET).unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(SOCKET)
        os.chmod(SOCKET, 0o660)
        listener.listen(8)
        listener.settimeout(1)
        deadline = 0
        while True:
            if time.monotonic() >= deadline:
                controller.refresh()
                deadline = time.monotonic() + 5
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            with connection, connection.makefile("rwb") as stream:
                connection.settimeout(2)
                try:
                    request = json.loads(stream.readline(4096))
                    if not isinstance(request, dict):
                        raise ValueError("请求格式错误")
                    result = controller.request(request)
                except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                    result = {"request_error": str(exc)}
                try:
                    stream.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
                    stream.flush()
                except OSError:
                    pass


def cleanup():
    controller = Controller()
    if not controller.policies:
        return
    found = inventory()
    unlimited = {"upload": None, "download": None}
    for key, policy in controller.policies.items():
        tap = "tap" + key.replace("/net", "i")
        row = found.get(key)
        if not Path("/sys/class/net", tap).exists():
            if own_ifb(key):
                ip("link", "del", "dev", ifb_name(key))
            continue
        if row and row["mac"] == policy["mac"] and row["ifindex"] and not row["native"]:
            apply(key, row, unlimited)
        elif own_ifb(key):
            raise Conflict(f"{key} 的网卡归属已变化，无法自动清理 IFB")


if __name__ == "__main__":
    if sys.argv[1:] == ["--cleanup"]:
        cleanup()
    else:
        serve()
