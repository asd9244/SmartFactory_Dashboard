"""6일차 결정 0026 근거: OPC UA로 설비 사건을 보낼 때 값 변수 구독 vs 이벤트 구독.
같은 사건 300개(같은 순간 3개씩, 최대 배속 간격)를 낼 때 몇 개가 도착하나. 결과: docs/eval/6일차-트윈-OPC-UA-근거.md

실행(Dashboard/에서): uv run --no-project --with asyncua python -I scripts/day6_opcua_var_vs_event.py <발행ms> <큐> <샘플링ms>
예: 50 1 0 / 500 1 0 / 500 0 100 / 500 10 0
"""

import asyncio
import logging
from asyncua import Client, Server, ua

logging.getLogger("asyncua").setLevel(logging.ERROR)
N, BURST = (
    300,
    3,
)  # 사건 300개, 같은 순간에 3개씩(상태 변화 + 가공 완료 + 작업 완료처럼)
URL = "opc.tcp://127.0.0.1:48410/t"


class H:
    def __init__(s):
        s.n = 0

    def datachange_notification(s, node, val, data):
        s.n += 1

    def event_notification(s, ev):
        s.n += 1


async def main():
    srv = Server()
    await srv.init()
    srv.set_endpoint(URL)
    idx = await srv.register_namespace("t")
    m = await srv.nodes.objects.add_object(idx, "M01")
    var = await m.add_variable(idx, "LastEvent", "")
    await var.set_writable()
    etype = await srv.create_custom_event_type(
        idx,
        "MachineEvent",
        ua.ObjectIds.BaseEventType,
        [("Payload", ua.VariantType.String)],
    )
    gen = await srv.get_event_generator(etype, m)
    async with srv:
        async with Client(URL) as c:
            hv, he = H(), H()
            import sys

            pub, q, samp = float(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
            sv = await c.create_subscription(pub, hv)
            await sv.subscribe_data_change(
                c.get_node(var.nodeid), queuesize=q, sampling_interval=samp
            )
            se = await c.create_subscription(50, he)
            await se.subscribe_events(c.get_node(m.nodeid), c.get_node(etype.nodeid))
            await asyncio.sleep(0.5)
            hv.n = 0  # 처음 값 알림 빼기
            for i in range(N // BURST):
                for k in range(BURST):
                    p = f"{i}-{k}"
                    await var.write_value(p)
                    gen.event.Payload = p
                    gen.event.Message = ua.LocalizedText(p)
                    await gen.trigger()
                await asyncio.sleep(1 / 60)  # 최대 배속 60: 현실 1/60초 = 공장 1분
            await asyncio.sleep(1.0)
            print(
                f"발행 {pub:g}ms 큐 {q} 샘플링 {samp:g}ms: 보낸 사건 {N}개(같은 순간 {BURST}개씩) -> 값 변수 구독 {hv.n}개, 이벤트 구독 {he.n}개"
            )


asyncio.run(main())
