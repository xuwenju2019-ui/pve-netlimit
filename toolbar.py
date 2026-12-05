import ipaddress
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

BUNDLE = Path("/usr/share/pve-manager/js/pvemanagerlib.js")
BEGIN = b"/* pve-netlimit:start */"
END = b"/* pve-netlimit:end */"
MARKED = re.compile(rb"(?m)^[ \t]*" + re.escape(BEGIN) + rb".*?" + re.escape(END) + rb"\r?\n", re.S)
ANCHOR = re.compile(rb"(?m)^([ \t]*)createCT,\r?\n(?=[ \t]*\{\s+pack: 'end',\s+margin: '[^']+',\s+id: 'userinfo',)")


def edit(original, operation, address=None):
    clean, count = MARKED.subn(b"", original)
    if count > 1 or BEGIN in clean or END in clean:
        raise ValueError("工具栏标记不完整，请检查 PVE 前端文件")
    if operation == "disable":
        return clean
    anchor = list(ANCHOR.finditer(clean))
    if len(anchor) != 1:
        raise ValueError("找不到唯一的 PVE 用户菜单位置")
    address = str(ipaddress.IPv4Address(address))
    entry = f"""/* pve-netlimit:start */
{{
    xtype: 'button',
    itemId: 'pveNetLimit',
    margin: '0 5 0 0',
    baseCls: 'x-btn',
    text: '\\u7f51\\u5361\\u9650\\u901f',
    style: {{ backgroundColor: '#1765ad', borderColor: '#1765ad' }},
    listeners: {{
        afterrender: (button) => button.getEl().down('.x-btn-inner')?.setStyle('color', '#fff'),
    }},
    handler: () => window.open('https://{address}:8443/', '_blank', 'noopener,noreferrer'),
}},
/* pve-netlimit:end */
"""
    match = anchor[0]
    indent = match.group(1)
    fragment = b"".join(indent + line + b"\n" for line in entry.encode().splitlines())
    return clean[:match.end()] + fragment + clean[match.end():]


def main():
    op = sys.argv[1]
    if op == "enable":
        version = subprocess.check_output(
            ["dpkg-query", "-W", "-f=${Version}", "pve-manager"], text=True,
        ).strip()
        if not re.match(r"^9\.2\.2(?:[-+~]|$)", version):
            raise ValueError(f"当前 PVE 版本 {version}，此入口仅针对 9.2.2")
    if not BUNDLE.exists() and op == "disable":
        return
    original = BUNDLE.read_bytes()
    patched = edit(original, op, sys.argv[2] if op == "enable" else None)
    if patched == original:
        return
    metadata = BUNDLE.stat()
    filename = None
    try:
        with tempfile.NamedTemporaryFile(dir=BUNDLE.parent, delete=False) as handle:
            filename = Path(handle.name)
            handle.write(patched)
            os.fchmod(handle.fileno(), stat.S_IMODE(metadata.st_mode))
            os.fchown(handle.fileno(), metadata.st_uid, metadata.st_gid)
        if BUNDLE.read_bytes() != original:
            raise ValueError("PVE 前端文件刚刚发生变化，请重试")
        filename.replace(BUNDLE)
    finally:
        if filename:
            filename.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from exc
