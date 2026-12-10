import asyncio
import json
import sys
import httpx
from rule_parser import compile_rule_text, eval_condition


def run_parser_self_tests():
    # Test 1: Outcome-first + 3-way AND + nested EITHER/OR + freeze + stop=True
    r1 = compile_rule_text({
        "id": "R-ATO-02",
        "priority": 10,
        "enabled": True,
        "text": (
            "Decline it as an account takeover and freeze the account when three things come together: "
            "the customer's latest SIM swap was 60 minutes ago or less, "
            "it's a transfer to a payee this customer has never paid before, "
            "and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment "
            "(a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. "
            "Once that matches, don't check any further rules."
        ),
    })
    assert r1["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}
    assert r1["stop"] is True
    assert eval_condition(r1["when"], {"f.mins_since_sim_swap": 15, "counterparty.is_new": True, "event.amount": 60000})

    # Test 2: Condition-first without "then" + stop=False
    r2 = compile_rule_text({
        "id": "R-ATO-03",
        "priority": 20,
        "enabled": True,
        "text": (
            "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
            "and their SIM was swapped 60 minutes ago or less, "
            "hold it for the analysts as an account takeover, and keep checking the rest."
        ),
    })
    assert r2["then"] == {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"}
    assert r2["stop"] is False
    assert eval_condition(r2["when"], {"f.failed_logins_45m": 2, "f.mins_since_sim_swap": 15})

    # Test 3: Bangla Unicode NFC + strict JSON types
    bn_word = "\u099c\u09b0\u09c1\u09b0\u09bf"
    r3 = compile_rule_text({
        "id": "R-SCAM-01",
        "priority": 30,
        "enabled": True,
        "text": f'If the memo contains any of these, ignoring case: "{bn_word}", "OTP", then hold it as a social engineering scam, and keep checking the rest.',
    })
    assert eval_condition(r3["when"], {"event.memo": f"\u098f\u099f\u09be {bn_word} \u099f\u09be\u0995\u09be"})
    assert not eval_condition({"fact": "counterparty.is_new", "op": "eq", "value": 1}, {"counterparty.is_new": True})

    print("[PASS] All deterministic parser & evaluator self-tests passed!")


async def _replay_night_async(base_url: str, json_path: str):
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    items = data if isinstance(data, list) else data.get("deliveries", data.get("events", data.get("steps", [])))
    waves = data.get("waves", []) if isinstance(data, dict) else []
    mismatches = 0

    async with httpx.AsyncClient(base_url=base_url, timeout=8.0) as client:
        h = await client.get("/health")
        assert h.status_code == 200, f"/health failed: {h.status_code} {h.text}"
        print(f"[PASS] GET /health -> {h.status_code} {h.json()}")

        async def send_and_check(item: dict):
            nonlocal mismatches
            req = dict(item.get("event", item.get("request", item)))
            req.pop("received_at", None)
            exp_status = item.get("status")
            exp_body = item.get("body", item.get("expected", item.get("response")))

            resp = await client.post("/decide", json=req)
            got = resp.json()
            ok = True
            if exp_status is not None and resp.status_code != exp_status:
                ok = False
                mismatches += 1
                print(f"   [MISMATCH] seq={req.get('seq')} status: expected={exp_status}, got={resp.status_code}")
            if isinstance(exp_body, dict):
                for k, v in exp_body.items():
                    if got.get(k) != v:
                        ok = False
                        mismatches += 1
                        print(f"   [MISMATCH] seq={req.get('seq')} key '{k}':\n      expected={v!r}\n      got     ={got.get(k)!r}")
            tag = "PASS" if ok else "FAIL"
            print(f"[{tag}] seq={req.get('seq')} ({req.get('type')}): HTTP {resp.status_code} -> {got.get('decision')}")

        i = 0
        while i < len(items):
            item = items[i]
            if item.get("wave") == "ooo" and "block" in item:
                blk = item["block"]
                group = []
                while i < len(items) and items[i].get("wave") == "ooo" and items[i].get("block") == blk:
                    group.append(items[i])
                    i += 1
                order = waves[blk].get("order") if blk < len(waves) else None
                if order:
                    by_seq = {g["event"]["seq"]: g for g in group}
                    ordered_group = [by_seq[s] for s in order if s in by_seq]
                else:
                    ordered_group = group

                tasks = []
                for g in ordered_group:
                    tasks.append(asyncio.create_task(send_and_check(g)))
                    await asyncio.sleep(0.15)
                await asyncio.gather(*tasks)
            else:
                await send_and_check(item)
                i += 1

    if mismatches == 0:
        print("\n[ALL PASS] Night 0 matched 100% of expected status codes, fields, facts, and explanations!")
    else:
        print(f"\n[FAILED] {mismatches} mismatch(es) found.")
        sys.exit(1)


def run_night_file(base_url: str, json_path: str):
    asyncio.run(_replay_night_async(base_url, json_path))


if __name__ == "__main__":
    run_parser_self_tests()
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    if len(sys.argv) > 2:
        run_night_file(url, sys.argv[2])
    else:
        print("Usage: python test_night0.py http://127.0.0.1:8000 Night_Watch_Night_0.json")