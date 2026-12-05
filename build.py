"""Build a Debian binary package from the local source tree."""
import gzip
import io
import sys
import tarfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
VERSION = "0.1.0"


def gzipped_tar(files):
    stream = io.BytesIO()
    with tarfile.open(mode="w", fileobj=stream, format=tarfile.USTAR_FORMAT) as archive:
        for source, path, permissions in files:
            data = (BASE / source).read_bytes()
            info = tarfile.TarInfo("./" + path)
            info.size = len(data)
            info.mode = permissions
            info.uname = info.gname = "root"
            archive.addfile(info, io.BytesIO(data))
    return gzip.compress(stream.getvalue(), mtime=0)


def ar_member(name, data):
    header = f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{0o100644:<8o}{len(data):<10}\x60\n"
    return header.encode("ascii") + data + (b"\n" if len(data) % 2 else b"")


def build(destination):
    app = ["agent.py", "web.py", "toolbar.py", "index.html", "panel.js", "panel.css"]
    units = ["pve-netlimit-agent.service", "pve-netlimit-web.service"]
    control = [(name, name, 0o755 if name != "control" else 0o644)
               for name in ("control", "postinst", "prerm")]
    data = [(f, f"usr/lib/pve-netlimit/{f}", 0o644) for f in app]
    data.extend((f, f"usr/lib/systemd/system/{f}", 0o644) for f in units)
    data.append(("netlimitctl", "usr/sbin/pve-netlimit", 0o755))
    data.append(("README.md", "usr/share/doc/pve-netlimit/README.md", 0o644))
    destination.write_bytes(b"!<arch>\n" + ar_member("debian-binary", b"2.0\n")
                            + ar_member("control.tar.gz", gzipped_tar(control))
                            + ar_member("data.tar.gz", gzipped_tar(data)))


if __name__ == "__main__":
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else BASE / f"pve-netlimit_{VERSION}_all.deb"
    build(output)
