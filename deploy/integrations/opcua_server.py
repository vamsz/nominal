"""OPC UA server (open-source asyncua) that plays a real CSV row by row into one variable per column, like a PLC on
a test stand. Run in its own venv (asyncua is not a REDline dependency).
Usage: python opcua_server.py <csv> <rows per second>"""
import asyncio, csv, sys

from asyncua import Server, ua


async def main(path: str, rate: float):
    rows = list(csv.reader(open(path, encoding="utf-8")))
    head, rows = rows[0], rows[1:]
    s = Server()
    await s.init()
    s.set_endpoint("opc.tcp://127.0.0.1:4840/redline/")
    s.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    ns = await s.register_namespace("urn:redline:test-stand")
    obj = await s.nodes.objects.add_object(ns, "Stand")
    var = {}
    for i, h in enumerate(head):
        if h != "time_s":
            var[i] = await obj.add_variable(ua.NodeId(h.split(" [")[0], ns), h.split(" [")[0], float(rows[0][i]))
    print("ns", ns, flush=True)
    async with s:
        for r in rows:
            for i, v in var.items():
                await v.write_value(float(r[i]))
            await asyncio.sleep(1 / rate)
        print("done", flush=True)
        await asyncio.sleep(3600)


asyncio.run(main(sys.argv[1], float(sys.argv[2])))
