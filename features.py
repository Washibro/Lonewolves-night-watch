from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

DHAKA_TZ = timezone(timedelta(hours=6))
OUTGOING_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}


def parse_iso_ts(ts_str: str) -> datetime:
    if not isinstance(ts_str, str) or not ts_str:
        raise ValueError("Invalid timestamp")
    if ts_str.endswith("Z"):
        ts_str = ts_str[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts_str)
    if dt.tzinfo is None:
        raise ValueError("Timestamp missing timezone")
    return dt


def _mins_between(now_dt: datetime, past_dt: datetime) -> int:
    diff_sec = (now_dt - past_dt).total_seconds()
    return int(diff_sec // 60)


def _in_window(past_dt: datetime, now_dt: datetime, mins: int) -> bool:
    """Inclusive rolling window [t - W, t]."""
    delta = (now_dt - past_dt).total_seconds()
    return 0 <= delta <= mins * 60


def extract_event_fields(ev: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten incoming event JSON into event.* keys for rule evaluation (never returned in facts)."""
    cust = ev.get("customer") or {}
    cp = ev.get("counterparty") or {}
    merch = ev.get("merchant") or {}
    ben = ev.get("beneficiary") or {}

    return {
        "event.type": ev.get("type"),
        "event.amount": ev.get("amount"),
        "event.account_id": ev.get("account_id"),
        "event.customer.id": cust.get("id"),
        "event.customer.segment": cust.get("segment"),
        "event.customer.age_band": cust.get("age_band"),
        "event.customer.account_age_days": cust.get("account_age_days"),
        "event.customer.last_active_days": cust.get("last_active_days"),
        "event.customer.avg_monthly_out": cust.get("avg_monthly_out"),
        "event.customer.home_geo": cust.get("home_geo"),
        "event.geo": ev.get("geo"),
        "event.device_id": ev.get("device_id"),
        "event.rail": ev.get("rail"),
        "event.memo": ev.get("memo"),
        "event.counterparty.account_id": cp.get("account_id"),
        "event.counterparty.bank": cp.get("bank"),
        "event.counterparty.name": cp.get("name"),
        "event.counterparty.first_seen": cp.get("first_seen"),
        "event.agent_id": ev.get("agent_id"),
        "event.card_id": ev.get("card_id"),
        "event.merchant.id": merch.get("id"),
        "event.merchant.category": merch.get("category"),
        "event.merchant.country": merch.get("country"),
        "event.entry_mode": ev.get("entry_mode"),
        "event.biller_category": ev.get("biller_category"),
        "event.source": ev.get("source"),
        "event.source_country": ev.get("source_country"),
        "event.success": ev.get("success"),
        "event.old_device_id": ev.get("old_device_id"),
        "event.new_device_id": ev.get("new_device_id"),
        "event.method": ev.get("method"),
        "event.beneficiary.account_id": ben.get("account_id"),
        "event.beneficiary.bank": ben.get("bank"),
        "event.beneficiary.name": ben.get("name"),
        "event.ref_seq": ev.get("ref_seq"),
        "event.verdict": ev.get("verdict"),
    }


def compute_fact(
    fact_name: str,
    ev: Dict[str, Any],
    ev_dt: datetime,
    history: List[Dict[str, Any]],
    balances: Dict[str, int],
    confirmed_fraud_cps: set,
) -> Any:
    """Compute a single built-in fact or rolling-window feature from prior session history."""
    acct_id = ev.get("account_id")
    cust_id = (ev.get("customer") or {}).get("id")
    cp_id = (ev.get("counterparty") or {}).get("account_id")
    cp_first_seen = (ev.get("counterparty") or {}).get("first_seen")
    dev_id = ev.get("device_id")
    card_id = ev.get("card_id")
    ev_type = ev.get("type")
    ev_amount = ev.get("amount")

    # --- Built-in facts ---
    if fact_name == "account.balance":
        return balances.get(acct_id)

    if fact_name == "txn.hour":
        return ev_dt.astimezone(DHAKA_TZ).hour

    if fact_name == "txn.geo_is_home":
        geo = ev.get("geo")
        home_geo = (ev.get("customer") or {}).get("home_geo")
        if geo is None or home_geo is None:
            return None
        return geo == home_geo

    if fact_name == "txn.amount_pct_of_monthly_avg":
        avg_out = (ev.get("customer") or {}).get("avg_monthly_out")
        if ev_amount is None or avg_out is None or avg_out <= 0:
            return None
        return int((ev_amount * 100) // avg_out)

    if fact_name == "counterparty.is_new":
        if cp_id is None:
            return None
        if cp_first_seen is not None:
            return False
        # Also check if paid earlier this night
        for h in history:
            if h["ev"].get("type") == "TRANSFER" and h["ev"].get("account_id") == acct_id:
                if (h["ev"].get("counterparty") or {}).get("account_id") == cp_id:
                    return False
        return True

    if fact_name == "counterparty.first_seen_days":
        if cp_first_seen is None:
            return None
        try:
            fs_dt = parse_iso_ts(cp_first_seen)
            return max(0, int((ev_dt - fs_dt).total_seconds() // 86400))
        except Exception:
            return None

    if fact_name == "counterparty.confirmed_fraud":
        if cp_id is None:
            return None
        return cp_id in confirmed_fraud_cps

    if fact_name == "counterparty.mins_since_beneficiary_add":
        if cp_id is None:
            return None
        latest = None
        for h in history:
            he = h["ev"]
            if he.get("type") == "BENEFICIARY_ADD" and he.get("account_id") == acct_id:
                if (he.get("beneficiary") or {}).get("account_id") == cp_id:
                    if latest is None or h["dt"] > latest:
                        latest = h["dt"]
        return None if latest is None else _mins_between(ev_dt, latest)

    # --- Rolling-window features f.* ---
    # Helper filters over prior events
    def prior_same_acct(types: set, mins: int):
        return [
            h for h in history
            if h["ev"].get("account_id") == acct_id
            and h["ev"].get("type") in types
            and _in_window(h["dt"], ev_dt, mins)
        ]

    def prior_same_cust(types: set, mins: int):
        return [
            h for h in history
            if (h["ev"].get("customer") or {}).get("id") == cust_id
            and h["ev"].get("type") in types
            and _in_window(h["dt"], ev_dt, mins)
        ]

    if fact_name == "f.agents_90m":
        agents = {
            h["ev"].get("agent_id")
            for h in prior_same_acct({"MFS_CASHOUT"}, 90)
            if h["ev"].get("agent_id")
        }
        return len(agents)

    if fact_name == "f.bills_20m":
        return len(prior_same_acct({"BILL_PAY"}, 20))

    if fact_name in ("f.card_cnt_5m", "f.card_count_10m", "f.card_txn_15m", "f.card_30m"):
        win = {"f.card_cnt_5m": 5, "f.card_count_10m": 10, "f.card_txn_15m": 15, "f.card_30m": 30}[fact_name]
        if not card_id:
            return 0
        return sum(
            1 for h in history
            if h["ev"].get("type") == "CARD_TXN"
            and h["ev"].get("card_id") == card_id
            and _in_window(h["dt"], ev_dt, win)
        )

    if fact_name == "f.small_card_10m":
        if not card_id:
            return 0
        return sum(
            1 for h in history
            if h["ev"].get("type") == "CARD_TXN"
            and h["ev"].get("card_id") == card_id
            and (h["ev"].get("amount") or 0) <= 100
            and _in_window(h["dt"], ev_dt, 10)
        )

    if fact_name in ("f.card_max_30m", "f.card_max_120m"):
        win = 30 if fact_name == "f.card_max_30m" else 120
        if not card_id:
            return None
        amts = [
            h["ev"]["amount"] for h in history
            if h["ev"].get("type") == "CARD_TXN"
            and h["ev"].get("card_id") == card_id
            and h["ev"].get("amount") is not None
            and _in_window(h["dt"], ev_dt, win)
        ]
        return max(amts) if amts else None

    if fact_name == "f.cash_count_60m":
        return len(prior_same_cust({"MFS_CASHOUT"}, 60))

    if fact_name == "f.cashouts_10m":
        return len(prior_same_acct({"MFS_CASHOUT"}, 10))

    if fact_name == "f.cash_max_45m":
        amts = [h["ev"]["amount"] for h in prior_same_acct({"MFS_CASHOUT"}, 45) if h["ev"].get("amount") is not None]
        return max(amts) if amts else None

    if fact_name in ("f.senders_15m", "f.cp_senders_30m", "f.payers_60m", "f.senders_to_cp_60m"):
        if not cp_id:
            return 0
        win = {"f.senders_15m": 15, "f.cp_senders_30m": 30, "f.payers_60m": 60, "f.senders_to_cp_60m": 60}[fact_name]
        senders = {
            h["ev"].get("account_id")
            for h in history
            if h["ev"].get("type") == "TRANSFER"
            and (h["ev"].get("counterparty") or {}).get("account_id") == cp_id
            and _in_window(h["dt"], ev_dt, win)
            and h["ev"].get("account_id")
        }
        if fact_name == "f.senders_to_cp_60m" and ev_type == "TRANSFER" and acct_id:
            senders.add(acct_id)
        return len(senders)

    if fact_name == "f.cust_amt_60m":
        return sum(h["ev"].get("amount", 0) for h in prior_same_cust(OUTGOING_TYPES, 60))

    if fact_name == "f.dev_big_60m":
        if not dev_id:
            return 0
        return sum(
            1 for h in history
            if h["ev"].get("type") in OUTGOING_TYPES
            and h["ev"].get("device_id") == dev_id
            and (h["ev"].get("amount") or 0) >= 10000
            and _in_window(h["dt"], ev_dt, 60)
        )

    if fact_name == "f.dev_fail_30m":
        if not dev_id:
            return 0
        return sum(
            1 for h in history
            if h["ev"].get("type") == "LOGIN"
            and h["ev"].get("success") is False
            and h["ev"].get("device_id") == dev_id
            and _in_window(h["dt"], ev_dt, 30)
        )

    if fact_name == "f.dev_people_60m":
        if not dev_id:
            return 0
        custs = {
            (h["ev"].get("customer") or {}).get("id")
            for h in history
            if h["ev"].get("device_id") == dev_id
            and _in_window(h["dt"], ev_dt, 60)
            and (h["ev"].get("customer") or {}).get("id")
        }
        return len(custs)

    if fact_name == "f.devices_60m":
        devs = {
            h["ev"].get("device_id")
            for h in prior_same_cust({"LOGIN"}, 60)
            if h["ev"].get("device_id")
        }
        return len(devs)

    if fact_name in ("f.failed_logins_20m", "f.failed_25m", "f.failed_logins_30m", "f.failed_logins_45m", "f.failed_logins_60m"):
        win = {
            "f.failed_logins_20m": 20,
            "f.failed_25m": 25,
            "f.failed_logins_30m": 30,
            "f.failed_logins_45m": 45,
            "f.failed_logins_60m": 60,
        }[fact_name]
        return sum(
            1 for h in prior_same_cust({"LOGIN"}, win)
            if h["ev"].get("success") is False
        )

    if fact_name == "f.last_memo":
        for h in reversed(history):
            he = h["ev"]
            if he.get("account_id") == acct_id and he.get("type") == "TRANSFER" and he.get("memo") is not None:
                return he.get("memo")
        return None

    if fact_name == "f.last_out_memo":
        for h in reversed(history):
            he = h["ev"]
            if he.get("account_id") == acct_id and he.get("type") in {"TRANSFER", "MFS_CASHOUT"} and he.get("memo") is not None:
                return he.get("memo")
        return None

    if fact_name == "f.last_reset_method":
        for h in reversed(history):
            he = h["ev"]
            if (he.get("customer") or {}).get("id") == cust_id and he.get("type") == "PASSWORD_RESET":
                return he.get("method")
        return None

    if fact_name == "f.new_device":
        for h in reversed(history):
            he = h["ev"]
            if (he.get("customer") or {}).get("id") == cust_id and he.get("type") == "DEVICE_CHANGE":
                return he.get("new_device_id")
        return None

    # Minutes since latest event of a given type
    if fact_name == "f.mins_since_sim_swap":
        for h in reversed(history):
            if (h["ev"].get("customer") or {}).get("id") == cust_id and h["ev"].get("type") == "SIM_SWAP":
                return _mins_between(ev_dt, h["dt"])
        return None

    if fact_name == "f.mins_since_device_change":
        for h in reversed(history):
            if (h["ev"].get("customer") or {}).get("id") == cust_id and h["ev"].get("type") == "DEVICE_CHANGE":
                return _mins_between(ev_dt, h["dt"])
        return None

    if fact_name == "f.mins_since_reset":
        for h in reversed(history):
            if (h["ev"].get("customer") or {}).get("id") == cust_id and h["ev"].get("type") == "PASSWORD_RESET":
                return _mins_between(ev_dt, h["dt"])
        return None

    if fact_name == "f.mins_since_fail":
        for h in reversed(history):
            he = h["ev"]
            if (he.get("customer") or {}).get("id") == cust_id and he.get("type") == "LOGIN" and he.get("success") is False:
                return _mins_between(ev_dt, h["dt"])
        return None

    if fact_name == "f.mins_since_login":
        for h in reversed(history):
            he = h["ev"]
            if (he.get("customer") or {}).get("id") == cust_id and he.get("type") == "LOGIN" and he.get("success") is True:
                return _mins_between(ev_dt, h["dt"])
        return None

    if fact_name == "f.mins_since_out":
        for h in reversed(history):
            he = h["ev"]
            if he.get("account_id") == acct_id and he.get("type") in OUTGOING_TYPES:
                return _mins_between(ev_dt, h["dt"])
        return None

    # Outgoing counts & sums
    if fact_name in ("f.out_count_10m", "f.out_count_15m", "f.out_count_20m", "f.out_count_25m", "f.out_count_30m", "f.out_cnt_60m"):
        win = {
            "f.out_count_10m": 10,
            "f.out_count_15m": 15,
            "f.out_count_20m": 20,
            "f.out_count_25m": 25,
            "f.out_count_30m": 30,
            "f.out_cnt_60m": 60,
        }[fact_name]
        return len(prior_same_acct(OUTGOING_TYPES, win))

    if fact_name in ("f.out_sum_15m", "f.out_sum_30m", "f.out_sum_30m_inc", "f.out_sum_60m", "f.out_sum_90m"):
        win = {
            "f.out_sum_15m": 15,
            "f.out_sum_30m": 30,
            "f.out_sum_30m_inc": 30,
            "f.out_sum_60m": 60,
            "f.out_sum_90m": 90,
        }[fact_name]
        total = sum(h["ev"].get("amount", 0) for h in prior_same_acct(OUTGOING_TYPES, win))
        if fact_name == "f.out_sum_30m_inc" and ev_type in OUTGOING_TYPES and isinstance(ev_amount, int):
            total += ev_amount
        return total

    if fact_name == "f.out_new_sum_90m":
        total = 0
        for h in prior_same_acct({"TRANSFER"}, 90):
            if h.get("was_new_cp"):
                total += h["ev"].get("amount", 0)
        return total

    if fact_name == "f.tr_max_60m":
        amts = [h["ev"]["amount"] for h in prior_same_acct({"TRANSFER"}, 60) if h["ev"].get("amount") is not None]
        return max(amts) if amts else None

    return None