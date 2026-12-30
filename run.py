"""Start Santa Photo Gifts: HTTP (MacBook screens + iPhone setup) and HTTPS (iPhone camera page)."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import uvicorn  # noqa: E402

from app import VERSION, certs, config, netinfo  # noqa: E402
from app.main import SERVERS, app  # noqa: E402


async def main():
    config.ensure_dirs()
    st = config.load_settings()
    ip = netinfo.primary_ip(st.get("lan_ip"))
    ips = [i for i in netinfo.lan_ips() if i] + ([st["lan_ip"]] if st.get("lan_ip") else [])
    servers = [uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=st["http_port"], log_level="warning"))]
    if st["phone_https"]:
        cert, key = certs.ensure_server_cert(ips, [netinfo.local_hostname()])
        servers.append(uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=st["https_port"], log_level="warning",
                                                     ssl_certfile=str(cert), ssl_keyfile=str(key), lifespan="off")))
    SERVERS[:] = servers
    print("=" * 60)
    print(f" 🎅 Santa Photo Gifts v{VERSION}")
    print(f"   Διαχείριση (MacBook):  http://127.0.0.1:{st['http_port']}/")
    print(f"   Τηλεόραση:             http://127.0.0.1:{st['http_port']}/tv")
    print(f"   Πρώτη ρύθμιση iPhone:  http://{ip}:{st['http_port']}/setup")
    print(f"   Δεδομένα:              {config.DATA_DIR}")
    print("   Για τερματισμό: Ctrl+C")
    print("=" * 60)
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
