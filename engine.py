import asyncio
import json
from typing import Any, Dict, List, Optional, Set, Tuple

from features import DHAKA_TZ, OUTGOING_TYPES, compute_fact, extract_event_fields, parse_iso_ts
from rule_parser import (
    CompilationError,
    collect_referenced_facts,
    compile_ruleset,
    eval_condition,
)

ALL_VALID_TYPES = {
    "SESSION_START",
    "SESSION_END",
    "RULES_UPDATE",
    "LOGIN",
    "DEVICE_CHANGE",
    "SIM_SWAP",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
    "ANALYST_VERDICT",
}

ACCOUNT_REQUIRED_TYPES = {
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
}

SEVERITY = {"APPROVE": 1, "HOLD": 2, "DECLINE": 3}


def _ack_response() -> Dict[str, Any]:
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class SessionState:
    def __init__(self, session_id: str, gap_timeout_ms: int = 1500):
        self.session_id = session_id
        self.gap_timeout_ms = gap_timeout_ms
        self.cond = asyncio.Condition()

        self.expected_seq: int = 0
        self.pending_seqs: Set[int] = set()
        self.seen_payloads: Dict[int, str] = {}
        self.seen_responses: Dict[int, Tuple[int, Dict[str, Any]]] = {}

        self.balances: Dict[str, int] = {}
        self.frozen_accounts: Set[str] = set()
        self.confirmed_fraud_cps: Set[str] = set()

        self.hold_limit_per_hour: Optional[int] = None
        self.holds_by_hour: Dict[str, int] = {}
        self.held_txns: Dict[int, Dict[str, Any]] = {}
        self.all_txns_by_seq: Dict[int, Dict[str, Any]] = {}

        self.compiled_ruleset: Dict[str, Any] = {
            "version": "default",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        }
        self.referenced_facts: List[str] = []
        self.history: List[Dict[str, Any]] = []


class NightWatchEngine:
    def __init__(self):
        self.sessions: Dict[str, SessionState] = {}
        self._global_lock = asyncio.Lock()

    def _validate_envelope(self, body: Any) -> Optional[Tuple[int, Dict[str, Any]]]:
        if not isinstance(body, dict):
            return 400, {"error": "MALFORMED_JSON"}

        for req in ("session_id", "seq", "type", "ts"):
            if req not in body or body[req] is None:
                return 400, {"error": "MISSING_FIELD"}

        if not isinstance(body["session_id"], str) or not body["session_id"].strip():
            return 400, {"error": "INVALID_FIELD"}

        seq = body["seq"]
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            return 400, {"error": "INVALID_FIELD"}

        ev_type = body["type"]
        if not isinstance(ev_type, str):
            return 400, {"error": "INVALID_FIELD"}
        if ev_type not in ALL_VALID_TYPES:
            return 400, {"error": "UNKNOWN_TYPE"}

        try:
            parse_iso_ts(body["ts"])
        except Exception:
            return 400, {"error": "INVALID_FIELD"}

        if ev_type in ACCOUNT_REQUIRED_TYPES:
            if not body.get("account_id"):
                return 400, {"error": "MISSING_FIELD"}
            if not isinstance(body["account_id"], str):
                return 400, {"error": "INVALID_FIELD"}

        if ev_type in OUTGOING_TYPES or ev_type in ("SALARY_CREDIT", "REMITTANCE_IN"):
            if "amount" not in body or body["amount"] is None:
                return 400, {"error": "MISSING_FIELD"}
            amt = body["amount"]
            if isinstance(amt, bool) or not isinstance(amt, int) or amt <= 0:
                return 400, {"error": "INVALID_FIELD"}

        if ev_type == "ANALYST_VERDICT":
            if body.get("ref_seq") is None or body.get("verdict") is None:
                return 400, {"error": "MISSING_FIELD"}
            if body["verdict"] not in ("FRAUD", "LEGIT"):
                return 400, {"error": "INVALID_FIELD"}

        if ev_type == "RULES_UPDATE":
            if body.get("ruleset") is None and body.get("rules") is None:
                return 400, {"error": "MISSING_FIELD"}

        return None

    async def handle_event(self, body: Any) -> Tuple[int, Dict[str, Any]]:
        err = self._validate_envelope(body)
        if err is not None:
            return err

        session_id = body["session_id"]
        seq = body["seq"]
        ev_type = body["type"]
        payload_sig = _canonical_json(body)

        async with self._global_lock:
            session = self.sessions.get(session_id)
            if session is None:
                if ev_type != "SESSION_START":
                    return 400, {"error": "UNKNOWN_SESSION"}
                cfg = body.get("config") if isinstance(body.get("config"), dict) else {}
                gap_ms = cfg.get("gap_timeout_ms", body.get("gap_timeout_ms", 1500))
                if isinstance(gap_ms, bool) or not isinstance(gap_ms, int) or gap_ms < 0:
                    gap_ms = 1500
                session = SessionState(session_id=session_id, gap_timeout_ms=gap_ms)
                session.expected_seq = seq
                self.sessions[session_id] = session

        async with session.cond:
            # 1. Idempotency check
            if seq in session.seen_payloads:
                if session.seen_payloads[seq] == payload_sig:
                    return session.seen_responses[seq]
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # 2. Stale check (already skipped after gap_timeout_ms)
            if seq < session.expected_seq:
                return 409, {"error": "STALE_SEQ"}

            # 3. Out-of-order buffering
            if seq > session.expected_seq:
                session.pending_seqs.add(seq)
                try:
                    timeout_sec = session.gap_timeout_ms / 1000.0
                    deadline = asyncio.get_running_loop().time() + timeout_sec
                    while seq > session.expected_seq:
                        remaining = deadline - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            if seq == min(session.pending_seqs):
                                session.expected_seq = seq
                                break
                            try:
                                await asyncio.wait_for(session.cond.wait(), timeout=0.05)
                            except asyncio.TimeoutError:
                                pass
                        else:
                            try:
                                await asyncio.wait_for(session.cond.wait(), timeout=remaining)
                            except asyncio.TimeoutError:
                                pass
                finally:
                    session.pending_seqs.discard(seq)

                if seq in session.seen_payloads:
                    if session.seen_payloads[seq] == payload_sig:
                        return session.seen_responses[seq]
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                if seq < session.expected_seq:
                    return 409, {"error": "STALE_SEQ"}

            # 4. Execute event at expected_seq
            status, resp = self._process_in_order(session, body)

            # 400 errors do NOT consume seq or alter state
            if status != 400:
                session.seen_payloads[seq] = payload_sig
                session.seen_responses[seq] = (status, resp)
                session.expected_seq = seq + 1
                session.cond.notify_all()

            return status, resp

    def _process_in_order(self, session: SessionState, ev: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        ev_type = ev["type"]
        ev_dt = parse_iso_ts(ev["ts"])
        seq = ev["seq"]

        # --- SESSION_START ---
        if ev_type == "SESSION_START":
            cfg = ev.get("config") if isinstance(ev.get("config"), dict) else {}
            accounts = cfg.get("accounts") if "accounts" in cfg else ev.get("accounts")
            if isinstance(accounts, dict):
                for aid, bal in accounts.items():
                    if isinstance(bal, dict):
                        session.balances[aid] = int(bal.get("balance", 0))
                    else:
                        session.balances[aid] = int(bal)
            elif isinstance(accounts, list):
                for a in accounts:
                    if isinstance(a, dict) and "account_id" in a:
                        session.balances[a["account_id"]] = int(a.get("balance", 0))

            for cap_key in (
                "hold_capacity_per_hour",
                "hold_limit_per_hour",
                "max_holds_per_hour",
                "analyst_capacity_per_hour",
                "hourly_hold_cap",
            ):
                val = cfg.get(cap_key, ev.get(cap_key))
                if isinstance(val, int) and not isinstance(val, bool):
                    session.hold_limit_per_hour = val
                    break

            ruleset = cfg.get("rules") or cfg.get("ruleset") or ev.get("rules") or ev.get("ruleset")
            if ruleset is not None:
                try:
                    compiled = compile_ruleset(ruleset)
                    session.compiled_ruleset = compiled
                    session.referenced_facts = collect_referenced_facts(compiled)
                except CompilationError:
                    return 422, {"error": "COMPILATION_FAILED"}

            return 200, _ack_response()

        # --- SESSION_END ---
        if ev_type == "SESSION_END":
            return 200, _ack_response()

        # --- RULES_UPDATE ---
        if ev_type == "RULES_UPDATE":
            ruleset = ev.get("ruleset") if ev.get("ruleset") is not None else ev.get("rules")
            try:
                compiled = compile_ruleset(ruleset)
                session.compiled_ruleset = compiled
                session.referenced_facts = collect_referenced_facts(compiled)
            except CompilationError:
                return 422, {"error": "COMPILATION_FAILED"}
            return 200, _ack_response()

        # Account existence check
        if ev_type in ACCOUNT_REQUIRED_TYPES:
            acct_id = ev["account_id"]
            if acct_id not in session.balances:
                return 400, {"error": "UNKNOWN_ACCOUNT"}

        # --- ANALYST_VERDICT ---
        if ev_type == "ANALYST_VERDICT":
            ref_seq = ev["ref_seq"]
            verdict = ev["verdict"]
            ref_txn = session.all_txns_by_seq.get(ref_seq)
            if ref_txn and verdict == "FRAUD":
                cp_id = ref_txn.get("cp_id")
                if cp_id:
                    session.confirmed_fraud_cps.add(cp_id)
                held = session.held_txns.get(ref_seq)
                if held and not held["resolved"]:
                    session.balances[held["account_id"]] += held["amount"]
                    held["resolved"] = True
            elif verdict == "LEGIT":
                held = session.held_txns.get(ref_seq)
                if held and not held["resolved"]:
                    held["resolved"] = True

            session.history.append({"ev": ev, "dt": ev_dt})
            return 200, _ack_response()

        # --- Credits ---
        if ev_type in ("SALARY_CREDIT", "REMITTANCE_IN"):
            acct_id = ev["account_id"]
            session.balances[acct_id] += ev["amount"]
            session.history.append({"ev": ev, "dt": ev_dt})
            return 200, _ack_response()

        # --- Non-financial customer events ---
        if ev_type not in OUTGOING_TYPES:
            session.history.append({"ev": ev, "dt": ev_dt})
            return 200, _ack_response()

        # --- Outgoing Payments: 7-Step Decision Pipeline ---
        acct_id = ev["account_id"]
        amount = ev["amount"]
        cp_id = (ev.get("counterparty") or {}).get("account_id")
        was_new_cp = compute_fact(
            "counterparty.is_new", ev, ev_dt, session.history, session.balances, session.confirmed_fraud_cps
        )

        # Step 1: Frozen account check
        if acct_id in session.frozen_accounts:
            resp = {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": session.balances[acct_id],
                "facts": {},
                "explanation": "DECLINE (ACCOUNT_FROZEN).",
            }
            session.all_txns_by_seq[seq] = {"account_id": acct_id, "amount": amount, "cp_id": cp_id}
            session.history.append({"ev": ev, "dt": ev_dt, "was_new_cp": was_new_cp})
            return 200, resp

        # Step 2: Insufficient balance check
        if amount > session.balances[acct_id]:
            resp = {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": session.balances[acct_id],
                "facts": {},
                "explanation": "DECLINE (INSUFFICIENT_FUNDS).",
            }
            session.all_txns_by_seq[seq] = {"account_id": acct_id, "amount": amount, "cp_id": cp_id}
            session.history.append({"ev": ev, "dt": ev_dt, "was_new_cp": was_new_cp})
            return 200, resp

        # Step 3: Compute only facts referenced by enabled rules
        computed_facts: Dict[str, Any] = {}
        for fname in session.referenced_facts:
            computed_facts[fname] = compute_fact(
                fname, ev, ev_dt, session.history, session.balances, session.confirmed_fraud_cps
            )

        eval_env = extract_event_fields(ev)
        eval_env.update(computed_facts)

        # Step 4: Evaluate rules in (priority ASC, id ASC) order
        matched_rules: List[str] = []
        reason_codes: List[str] = []
        best_decision: Optional[str] = None
        should_freeze = False

        for rule in session.compiled_ruleset["rules"]:
            if eval_condition(rule["when"], eval_env):
                matched_rules.append(rule["id"])
                r_dec = rule["then"]["decision"]
                r_reason = rule["then"]["reason"]
                if r_reason and r_reason != "NONE" and r_reason not in reason_codes:
                    reason_codes.append(r_reason)
                if r_dec == "DECLINE" and rule["then"].get("freeze", False):
                    should_freeze = True

                if best_decision is None or SEVERITY[r_dec] > SEVERITY[best_decision]:
                    best_decision = r_dec

                if rule["stop"]:
                    break

        if best_decision is None:
            default_out = session.compiled_ruleset.get("default") or {"decision": "APPROVE", "reason": "NONE"}
            best_decision = default_out.get("decision", "APPROVE")
            reason_codes = [default_out.get("reason", "NONE")]
        elif not reason_codes:
            reason_codes = ["NONE"]

        # Step 5: Hourly analyst hold limit check
        hour_bucket = ev_dt.astimezone(DHAKA_TZ).strftime("%Y-%m-%d %H")
        if best_decision == "HOLD" and session.hold_limit_per_hour is not None:
            used = session.holds_by_hour.get(hour_bucket, 0)
            if used >= session.hold_limit_per_hour:
                best_decision = "DECLINE"

        # Step 6: Apply bank ledger mutation
        actions: List[str] = []
        if best_decision == "APPROVE":
            session.balances[acct_id] -= amount
        elif best_decision == "HOLD":
            session.balances[acct_id] -= amount
            session.holds_by_hour[hour_bucket] = session.holds_by_hour.get(hour_bucket, 0) + 1
            session.held_txns[seq] = {
                "account_id": acct_id,
                "amount": amount,
                "cp_id": cp_id,
                "resolved": False,
            }
        elif best_decision == "DECLINE":
            if should_freeze:
                session.frozen_accounts.add(acct_id)
                actions.append("FREEZE_ACCOUNT")

        # Step 7: Record in night history
        session.all_txns_by_seq[seq] = {"account_id": acct_id, "amount": amount, "cp_id": cp_id}
        session.history.append({"ev": ev, "dt": ev_dt, "was_new_cp": was_new_cp})

        facts_str = ", ".join(
            f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in computed_facts.items()
        )
        if matched_rules:
            explanation = (
                f"{best_decision} by {', '.join(matched_rules)} "
                f"({', '.join(reason_codes)}); facts: {facts_str}."
            )
        else:
            explanation = (
                f"{best_decision} ({', '.join(reason_codes)}); facts: {facts_str}."
                if facts_str
                else f"{best_decision} ({', '.join(reason_codes)})."
            )

        return 200, {
            "decision": best_decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": session.balances[acct_id],
            "facts": computed_facts,
            "explanation": explanation,
        }