import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple


class CompilationError(Exception):
    pass


VALID_FACTS = {
    # Event fields
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
    # Built-in facts
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
    # Rolling-window features
    "f.agents_90m",
    "f.bills_20m",
    "f.card_30m",
    "f.card_cnt_5m",
    "f.card_count_10m",
    "f.card_max_120m",
    "f.card_max_30m",
    "f.card_txn_15m",
    "f.cash_count_60m",
    "f.cash_max_45m",
    "f.cashouts_10m",
    "f.cp_senders_30m",
    "f.cust_amt_60m",
    "f.dev_big_60m",
    "f.dev_fail_30m",
    "f.dev_people_60m",
    "f.devices_60m",
    "f.failed_25m",
    "f.failed_logins_20m",
    "f.failed_logins_30m",
    "f.failed_logins_45m",
    "f.failed_logins_60m",
    "f.last_memo",
    "f.last_out_memo",
    "f.last_reset_method",
    "f.mins_since_device_change",
    "f.mins_since_fail",
    "f.mins_since_login",
    "f.mins_since_out",
    "f.mins_since_reset",
    "f.mins_since_sim_swap",
    "f.new_device",
    "f.out_cnt_60m",
    "f.out_count_10m",
    "f.out_count_15m",
    "f.out_count_20m",
    "f.out_count_25m",
    "f.out_count_30m",
    "f.out_new_sum_90m",
    "f.out_sum_30m_inc",
    "f.out_sum_15m",
    "f.out_sum_30m",
    "f.out_sum_60m",
    "f.out_sum_90m",
    "f.payers_60m",
    "f.senders_15m",
    "f.senders_to_cp_60m",
    "f.small_card_10m",
    "f.tr_max_60m",
}

EVENT_TYPE_MAP = {
    "login": "LOGIN",
    "device change": "DEVICE_CHANGE",
    "sim swap": "SIM_SWAP",
    "password reset": "PASSWORD_RESET",
    "beneficiary add": "BENEFICIARY_ADD",
    "transfer": "TRANSFER",
    "mfs cash-out": "MFS_CASHOUT",
    "mfs cashout": "MFS_CASHOUT",
    "card payment": "CARD_TXN",
    "bill payment": "BILL_PAY",
    "salary credit": "SALARY_CREDIT",
    "incoming remittance": "REMITTANCE_IN",
    "analyst verdict": "ANALYST_VERDICT",
}


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def _mask_protected(s: str) -> str:
    """Mask quoted strings and parentheticals so top-level splitters ignore commas/and/or inside them."""
    out = list(s)
    in_q = False
    depth = 0
    for i, ch in enumerate(s):
        if ch == '"' and (i == 0 or s[i - 1] != "\\"):
            in_q = not in_q
            out[i] = "_"
        elif in_q:
            out[i] = "_"
        elif ch == "(":
            depth += 1
            out[i] = "_"
        elif ch == ")":
            depth = max(0, depth - 1)
            out[i] = "_"
        elif depth > 0:
            out[i] = "_"
    return "".join(out)


def _split_top_level(s: str, sep_pattern: str) -> List[str]:
    masked = _mask_protected(s)
    parts: List[str] = []
    last = 0
    for m in re.finditer(sep_pattern, masked, flags=re.IGNORECASE):
        parts.append(s[last : m.start()].strip())
        last = m.end()
    parts.append(s[last:].strip())
    return [p for p in parts if p]


def _parse_literal(raw: str) -> Any:
    raw = raw.strip().rstrip(".,;")
    m_num = re.fullmatch(r"(?:the\s+)?number\s+(-?\d+)", raw, flags=re.IGNORECASE)
    if m_num:
        return int(m_num.group(1))
    m_str = re.fullmatch(r'(?:the\s+)?string\s+"((?:[^"\\]|\\.)*)"', raw, flags=re.IGNORECASE)
    if m_str:
        return m_str.group(1).replace('\\"', '"')
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    m_q = re.fullmatch(r'"((?:[^"\\]|\\.)*)"', raw)
    if m_q:
        return m_q.group(1).replace('\\"', '"')
    m_int = re.fullmatch(r"(-?\d+)(?:\s*(?:taka|minutes?|mins?|days?|times?|%|percent))?", raw, flags=re.IGNORECASE)
    if m_int:
        return int(m_int.group(1))
    return raw


def _parse_list_literals(raw: str) -> List[Any]:
    raw = raw.strip().rstrip(".,;")
    if re.search(r"empty\s+list", raw, flags=re.IGNORECASE):
        return []
    parts = _split_top_level(raw, r"\s*,\s*(?:or\s+|and\s+)?|\s+or\s+")
    items: List[Any] = []
    for p in parts:
        p = re.sub(r"^(?:and|or)\s+", "", p.strip(), flags=re.IGNORECASE).strip()
        if p:
            items.append(_parse_literal(p))
    return items


def _extract_stop_flag(text: str) -> Tuple[str, bool]:
    """Strip the mandatory stop/continue clause from anywhere at the tail of the rule."""
    stop_patterns = [
        r"(?:[.;,]\s*|\s+)(?:once\s+that\s+matches\s*,\s*)?(?:and\s+)?(?:don't|do\s+not)\s+check\s+any\s+further\s+rules\.?\s*$",
        r"(?:[.;,]\s*|\s+)(?:and\s+)?stop\s+checking\s+further\s+rules\.?\s*$",
    ]
    for pat in stop_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            return text[: m.start()].strip(), True

    cont_patterns = [
        r"(?:[.;,]\s*|\s+)(?:and\s+)?keep\s+checking\s+the\s+rest(?:\s+of\s+the\s+rules)?\.?\s*$",
        r"(?:[.;,]\s*|\s+)(?:and\s+)?continue\s+checking\s+(?:the\s+rest|further\s+rules)\.?\s*$",
    ]
    for pat in cont_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            return text[: m.start()].strip(), False

    raise CompilationError(f"Missing stop/continue directive in rule: {text}")


def _parse_outcome(outcome_text: str) -> Dict[str, Any]:
    low = outcome_text.lower()
    if re.search(r"\bdecline\s+it\b|\bdecline\b", low):
        decision = "DECLINE"
    elif re.search(r"\bhold\s+it\b|\bhold\b", low):
        decision = "HOLD"
    elif re.search(r"\bapprove\s+it\b|\bapprove\b", low):
        decision = "APPROVE"
    else:
        raise CompilationError(f"Missing decision in outcome: {outcome_text}")

    if "account takeover" in low:
        reason = "ACCOUNT_TAKEOVER"
    elif "mule activity" in low:
        reason = "MULE_ACTIVITY"
    elif "social engineering scam" in low:
        reason = "SOCIAL_ENGINEERING_SCAM"
    elif "card testing" in low:
        reason = "CARD_TESTING"
    elif "dormant reactivation" in low:
        reason = "DORMANT_REACTIVATION"
    elif "no fraud reason" in low or decision == "APPROVE":
        reason = "NONE"
    else:
        raise CompilationError(f"Missing fraud reason in outcome: {outcome_text}")

    then: Dict[str, Any] = {"decision": decision, "reason": reason}
    if decision == "DECLINE":
        then["freeze"] = "freeze the account" in low
    return then


def _extract_operator_and_value(clause: str) -> Tuple[Optional[str], Any]:
    """Extract comparison operator and value, ignoring noun modifiers like 'of at least 10000 Taka'."""
    cleaned = re.sub(r"\bof\s+at\s+least\s+10000\s+taka\b", "", clause, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bof\s+at\s+most\s+100\s+taka\b", "", cleaned, flags=re.IGNORECASE)

    if re.search(r"\bis\s+missing(?:\s+or\s+null)?\b|\bis\s+null\b", cleaned, flags=re.IGNORECASE):
        return "is_missing", None

    m_ca = re.search(
        r"\bcontains\s+any\s+of\s+these(?:\s*,\s*ignoring\s+case)?\s*:\s*(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m_ca:
        return "contains_any", _parse_list_literals(m_ca.group(1))

    m_nin = re.search(r"\bis\s+none\s+of(?:\s+these)?\s*:?\s*(.+)$", cleaned, flags=re.IGNORECASE)
    if m_nin:
        return "not_in", _parse_list_literals(m_nin.group(1))

    m_in = re.search(r"\bis\s+one\s+of(?:\s+these)?\s*:?\s*(.+)$", cleaned, flags=re.IGNORECASE)
    if m_in:
        return "in", _parse_list_literals(m_in.group(1))

    m_neq = re.search(
        r"\bis\s+(?:not\s+equal\s+to|something\s+other\s+than)\s+(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m_neq:
        return "neq", _parse_literal(m_neq.group(1))

    # Numeric comparisons (pick the LAST match so window numbers in descriptions aren't misread)
    num_pat = r"((?:the\s+number\s+)?-?\d+)"
    unit_pat = r"(?:\s*(?:taka|minutes?|mins?|days?|times?|%|percent))?"

    matches_gte1 = list(re.finditer(rf"\bat\s+least\s+{num_pat}", cleaned, flags=re.IGNORECASE))
    if matches_gte1:
        return "gte", _parse_literal(matches_gte1[-1].group(1))

    matches_gte2 = list(re.finditer(rf"{num_pat}{unit_pat}\s+or\s+more\b", cleaned, flags=re.IGNORECASE))
    if matches_gte2:
        return "gte", _parse_literal(matches_gte2[-1].group(1))

    matches_lte1 = list(re.finditer(rf"\b(?:no\s+more\s+than|at\s+most)\s+{num_pat}", cleaned, flags=re.IGNORECASE))
    if matches_lte1:
        return "lte", _parse_literal(matches_lte1[-1].group(1))

    matches_lte2 = list(
        re.finditer(rf"{num_pat}{unit_pat}(?:\s+ago)?\s+or\s+less\b", cleaned, flags=re.IGNORECASE)
    )
    if matches_lte2:
        return "lte", _parse_literal(matches_lte2[-1].group(1))

    matches_gt = list(re.finditer(rf"\b(?:more|greater)\s+than\s+{num_pat}", cleaned, flags=re.IGNORECASE))
    if matches_gt:
        return "gt", _parse_literal(matches_gt[-1].group(1))

    matches_lt = list(re.finditer(rf"\b(?:less|fewer)\s+than\s+{num_pat}", cleaned, flags=re.IGNORECASE))
    if matches_lt:
        return "lt", _parse_literal(matches_lt[-1].group(1))

    m_eq = re.search(r"\b(?:equals|is\s+equal\s+to)\s+(.+)$", cleaned, flags=re.IGNORECASE)
    if m_eq:
        return "eq", _parse_literal(m_eq.group(1))

    m_is_lit = re.search(
        r'\b(?:is|was)\s+((?:the\s+(?:number|string)\s+)?(?:"(?:[^"\\]|\\.)*"|-?\d+|true|false|null))\s*$',
        cleaned,
        flags=re.IGNORECASE,
    )
    if m_is_lit:
        return "eq", _parse_literal(m_is_lit.group(1))

    return None, None


def _identify_fact(clause: str) -> str:
    """Map spoken-English phrase to exact Keyword Table key, or unknown.* for deliberate fake metrics."""
    low = clause.lower()

    # Deliberate unknown/fake metrics (§1.6)
    if any(k in low for k in ["risk score", "trust score", "credit score", "fraud score"]):
        return "unknown.fake_metric"

    # 1. Rolling-window features f.* (disambiguate window, grouping key, and current-event inclusion)
    if "agent" in low and "90 minute" in low:
        return "f.agents_90m"
    if "bill payment" in low and "20 minute" in low:
        return "f.bills_20m"

    # Card features
    if "card payment" in low and ("100" in low or "at most 100" in low) and "10 minute" in low:
        return "f.small_card_10m"
    if "largest" in low and "card payment" in low:
        if "120 minute" in low:
            return "f.card_max_120m"
        if "30 minute" in low:
            return "f.card_max_30m"
        return "unknown.card_max_window"
    if "card payment" in low and ("same card" in low or "this card" in low):
        if "5 minute" in low:
            return "f.card_cnt_5m"
        if "10 minute" in low:
            return "f.card_count_10m"
        if "15 minute" in low:
            return "f.card_txn_15m"
        if "30 minute" in low:
            return "f.card_30m"
        if "minute" in low:
            return "unknown.card_window"

    # MFS cash-out features
    if "largest" in low and ("mfs cash-out" in low or "mfs cashout" in low):
        if "45 minute" in low:
            return "f.cash_max_45m"
        return "unknown.cash_max_window"
    if ("mfs cash-out" in low or "mfs cashout" in low) and "outgoing payment" not in low:
        if "60 minute" in low and "customer" in low:
            return "f.cash_count_60m"
        if "10 minute" in low:
            return "f.cashouts_10m"
        if "minute" in low:
            return "unknown.cash_window"

    # Counterparty / payee sender counts (payers_60m vs senders_to_cp_60m)
    if ("payee" in low or "beneficiary" in low) and ("different" in low or "sender" in low or "account" in low):
        if "30 minute" in low:
            return "f.cp_senders_30m"
        if "15 minute" in low:
            return "f.senders_15m"
        if "60 minute" in low:
            if "including" in low or "current event also counts" in low or "also counts" in low:
                return "f.senders_to_cp_60m"
            return "f.payers_60m"
        if "minute" in low:
            return "unknown.cp_senders_window"

    # Customer amount sum with login/transfer 60m
    if ("sum" in low or "total" in low) and "60 minute" in low and "customer" in low and "login" in low:
        return "f.cust_amt_60m"

    # Device features
    if "device" in low and ("10000" in low or "at least 10000" in low) and "60 minute" in low:
        return "f.dev_big_60m"
    if "device" in low and ("failed" in low or "fail" in low) and "log" in low and "30 minute" in low:
        return "f.dev_fail_30m"
    if "different" in low and ("customer" in low or "people" in low) and "device" in low and "60 minute" in low:
        return "f.dev_people_60m"
    if "different" in low and "device" in low and "log" in low and "60 minute" in low:
        return "f.devices_60m"

    # Failed logins by customer
    if ("failed" in low or "fail" in low) and "log" in low:
        if "25 minute" in low:
            return "f.failed_25m"
        if "20 minute" in low:
            return "f.failed_logins_20m"
        if "30 minute" in low:
            return "f.failed_logins_30m"
        if "45 minute" in low:
            return "f.failed_logins_45m"
        if "60 minute" in low:
            return "f.failed_logins_60m"
        if "minute" in low and "since" not in low and "ago" not in low:
            return "unknown.failed_logins_window"

    # Latest memo / reset method / new device
    if "memo" in low and ("latest" in low or "last" in low or "previous" in low):
        if "cash-out" in low or "cashout" in low:
            return "f.last_out_memo"
        return "f.last_memo"
    if ("method" in low or "way" in low) and "password reset" in low:
        return "f.last_reset_method"
    if "new device" in low and "device change" in low and "minute" not in low:
        return "f.new_device"

    # Minutes since ...
    if "sim" in low and ("swap" in low or "swapped" in low) and "minute" in low:
        return "f.mins_since_sim_swap"
    if "device change" in low and "minute" in low:
        return "f.mins_since_device_change"
    if "password reset" in low and "minute" in low:
        return "f.mins_since_reset"
    if ("failed login" in low or "failed to log in" in low) and "minute" in low:
        return "f.mins_since_fail"
    if ("successful login" in low or "logged in" in low) and "minute" in low:
        return "f.mins_since_login"
    if ("outgoing payment" in low or "transfers, mfs cash-outs" in low) and "minute" in low and (
        "since" in low or "ago" in low or "latest" in low or "last" in low
    ):
        return "f.mins_since_out"

    # Outgoing sums and counts
    if ("new payee" in low or "never paid before" in low) and ("sum" in low or "total" in low) and "90 minute" in low:
        return "f.out_new_sum_90m"
    if "outgoing payment" in low or "transfers, mfs cash-outs" in low:
        if "sum" in low or "total" in low:
            if "30 minute" in low:
                if "including" in low or "current event also counts" in low or "also counts" in low:
                    return "f.out_sum_30m_inc"
                return "f.out_sum_30m"
            if "15 minute" in low:
                return "f.out_sum_15m"
            if "60 minute" in low:
                return "f.out_sum_60m"
            if "90 minute" in low:
                return "f.out_sum_90m"
            return "unknown.out_sum_window"
        else:
            if "10 minute" in low:
                return "f.out_count_10m"
            if "15 minute" in low:
                return "f.out_count_15m"
            if "20 minute" in low:
                return "f.out_count_20m"
            if "25 minute" in low:
                return "f.out_count_25m"
            if "30 minute" in low:
                return "f.out_count_30m"
            if "60 minute" in low:
                return "f.out_cnt_60m"
            if "minute" in low:
                return "unknown.out_count_window"

    if "largest" in low and "transfer" in low and "60 minute" in low:
        return "f.tr_max_60m"

    # 2. Built-in facts
    if "confirmed" in low and "fraud" in low:
        return "counterparty.confirmed_fraud"
    if ("never paid before" in low or "new payee" in low or "payee is new" in low) and "minute" not in low and "day" not in low:
        return "counterparty.is_new"
    if "first paid this payee" in low and "day" in low:
        return "counterparty.first_seen_days"
    if "added this payee as a beneficiary" in low or ("beneficiary" in low and "minute" in low):
        return "counterparty.mins_since_beneficiary_add"
    if ("percentage" in low or "percent" in low or "%" in low) and "monthly" in low:
        return "txn.amount_pct_of_monthly_avg"
    if ("home city" in low or "home district" in low or "usual city" in low or "home geo" in low) and (
        "same as" in low or "matches" in low or "is in" in low or "is not in" in low or "outside" in low
    ):
        return "txn.geo_is_home"
    if "hour" in low and ("dhaka" in low or "clock" in low or "event happened" in low):
        return "txn.hour"
    if "available balance" in low or "could still spend" in low or "account balance" in low:
        return "account.balance"

    # 3. Event fields
    if "event type" in low:
        return "event.type"
    if "memo" in low:
        return "event.memo"
    if "rail" in low:
        return "event.rail"
    if "segment" in low:
        return "event.customer.segment"
    if "age band" in low:
        return "event.customer.age_band"
    if "account was opened" in low or "account age" in low:
        return "event.customer.account_age_days"
    if "last active" in low:
        return "event.customer.last_active_days"
    if "average monthly" in low or "monthly outgoing" in low:
        return "event.customer.avg_monthly_out"
    if "home city" in low or "home district" in low or "usual city" in low:
        return "event.customer.home_geo"
    if "merchant" in low and "category" in low:
        return "event.merchant.category"
    if "merchant" in low and "country" in low:
        return "event.merchant.country"
    if "merchant" in low:
        return "event.merchant.id"
    if "entry mode" in low:
        return "event.entry_mode"
    if "biller" in low or "bill category" in low:
        return "event.biller_category"
    if "source country" in low or "abroad" in low or "remittance came from" in low:
        return "event.source_country"
    if "salary" in low and "who paid" in low:
        return "event.source"
    if "payee's bank" in low or "payee bank" in low:
        return "event.counterparty.bank"
    if "payee's name" in low or "payee name" in low:
        return "event.counterparty.name"
    if "payee's account" in low or "payee account" in low:
        return "event.counterparty.account_id"
    if "saved payee's bank" in low:
        return "event.beneficiary.bank"
    if "saved payee's name" in low:
        return "event.beneficiary.name"
    if "saved payee" in low:
        return "event.beneficiary.account_id"
    if "agent" in low:
        return "event.agent_id"
    if "card" in low:
        return "event.card_id"
    if "device" in low:
        return "event.device_id"
    if "city" in low or "district" in low or "where this event" in low:
        return "event.geo"
    if "amount" in low or "taka" in low:
        return "event.amount"

    return "unknown.unrecognized_fact"


def _parse_leaf(clause: str) -> Dict[str, Any]:
    c = clause.strip().rstrip(".,;")
    c = re.sub(r"^(?:that|whether|when|if)\s+", "", c, flags=re.IGNORECASE).strip()
    low = c.lower()

    # Exact §1.7 shorthand phrases
    if re.search(
        r"transfer\s+to\s+a\s+payee\s+(?:they|this\s+customer)\s+(?:have|has)\s+never\s+paid\s+before",
        low,
    ):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    m_et = re.fullmatch(
        r"(?:it(?:'s|\s+is)\s+a\s+|the\s+event\s+is\s+a\s+)(transfer|mfs\s+cash-?out|card\s+payment|bill\s+payment|login)",
        low,
    )
    if m_et:
        et_val = EVENT_TYPE_MAP[m_et.group(1).replace("cashout", "cash-out")]
        return {"fact": "event.type", "op": "eq", "value": et_val}

    m_rail = re.search(r"\b(?:sent\s+by|over|using)\s+(NPSB|BEFTN|RTGS|INTERNAL)\b", c)
    if m_rail and "is one of" not in low and "is none of" not in low:
        return {"fact": "event.rail", "op": "eq", "value": m_rail.group(1)}

    if re.search(r"\bat\s+a\s+point\s+of\s+sale\b|\bpoint\s+of\s+sale\b", low) and "is one of" not in low:
        return {"fact": "event.entry_mode", "op": "eq", "value": "POS"}
    if re.search(r"\bonline\s+card\s+payment\b|\bcard\s+not\s+present\b", low) and "is one of" not in low:
        return {"fact": "event.entry_mode", "op": "eq", "value": "ECOM"}

    seg_map = {
        "elderly": "ELDERLY",
        "student": "STUDENT",
        "salaried": "SALARIED",
        "business": "BUSINESS",
        "expat family": "EXPAT_FAMILY",
        "general": "GENERAL",
    }
    for word, code in seg_map.items():
        if re.search(rf"\b{word}\s+customer", low) and "is one of" not in low and "is none of" not in low:
            return {"fact": "event.customer.segment", "op": "eq", "value": code}

    if "aged 60 or more" in low:
        return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}
    m_ab = re.search(r"\baged\s+(18-25|26-35|36-45|46-59|60\+)\b", low)
    if m_ab:
        return {"fact": "event.customer.age_band", "op": "eq", "value": m_ab.group(1)}

    # Boolean shorthands (only when no explicit comparison operator is present)
    if "equals" not in low and "is equal to" not in low and "is missing" not in low:
        if "confirmed" in low and "fraud" in low:
            return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": "not" not in low}
        if ("never paid before" in low or "payee is new" in low) and "minute" not in low and "day" not in low:
            return {"fact": "counterparty.is_new", "op": "eq", "value": True}
        if ("home city" in low or "home district" in low or "usual city" in low) and (
            "outside" in low or "not in" in low or "different from" in low
        ):
            return {"fact": "txn.geo_is_home", "op": "eq", "value": False}
        if ("home city" in low or "home district" in low or "usual city" in low) and (
            "in their" in low or "same as" in low or "matches" in low
        ):
            return {"fact": "txn.geo_is_home", "op": "eq", "value": True}

    fact = _identify_fact(c)
    op, val = _extract_operator_and_value(c)

    if op is None:
        m_eq_plain = re.search(r"\b(?:equals|is)\s+([A-Za-z0-9_+-]+)\s*$", c)
        if m_eq_plain:
            op = "eq"
            val = _parse_literal(m_eq_plain.group(1))
        else:
            raise CompilationError(f"Cannot parse operator in leaf clause: {clause}")

    return {"fact": fact, "op": op, "value": val}


def _parse_condition(cond_text: str, depth: int = 0) -> Dict[str, Any]:
    if depth > 7:
        raise CompilationError("Maximum nesting depth exceeded")
    s = cond_text.strip().rstrip(".,;")
    s = re.sub(r"^(?:when|if)\s+", "", s, flags=re.IGNORECASE).strip()
    low = s.lower()

    if not s:
        raise CompilationError("Empty condition")

    # Empty list rules (§1.7)
    if "all of an empty list of conditions" in low:
        return {"all": []}
    if "any of an empty list of conditions" in low or "one of an empty list of conditions" in low:
        return {"any": []}

    # Negation wrapper: "it is not the case that ..."
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, flags=re.IGNORECASE)
    if m_not:
        return {"not": _parse_condition(m_not.group(1), depth + 1)}

    # Explicit group headers
    m_all_hdr = re.match(
        r"^(?:all\s+of\s+these|(?:two|three|four|five|six|\d+)\s+things(?:\s+come\s+together)?)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_all_hdr:
        parts = _split_top_level(m_all_hdr.group(1), r"\s*,\s*(?:and\s+)?|\s+and\s+")
        return {"all": [_parse_condition(p, depth + 1) for p in parts]}

    m_any_hdr = re.match(r"^(?:any\s+(?:one\s+)?of\s+these|at\s+least\s+one\s+of\s+these)\s*:\s*(.+)$", s, flags=re.IGNORECASE)
    if m_any_hdr:
        parts = _split_top_level(m_any_hdr.group(1), r"\s*,\s*(?:or\s+)?|\s+or\s+(?!more\b|less\b|null\b)")
        return {"any": [_parse_condition(p, depth + 1) for p in parts]}

    # Top-level "both X and Y"
    if low.startswith("both "):
        parts = _split_top_level(s[5:].strip(), r"\s+and\s+")
        if len(parts) >= 2:
            return {"all": [_parse_condition(p, depth + 1) for p in parts]}

    # Top-level "either X or Y"
    if low.startswith("either "):
        parts = _split_top_level(s[7:].strip(), r"\s+or\s+(?!more\b|less\b|null\b)")
        if len(parts) >= 2:
            return {"any": [_parse_condition(p, depth + 1) for p in parts]}

    # Split top-level conjunctions (", and " / " and " / ", " when not inside "contains any of these:" or "is one of:")
    if not re.search(r"\b(?:contains\s+any\s+of\s+these|is\s+(?:one|none)\s+of)\b", low):
        and_parts = _split_top_level(
            s,
            r"\s*,\s*(?:on\s+top\s+of\s+(?:both|all)\s+of\s+those\s+)?(?:and\s+)?|\s+and\s+",
        )
        cleaned_and: List[str] = []
        for p in and_parts:
            p = re.sub(r"^(?:on\s+top\s+of\s+(?:both|all)\s+of\s+those\s+|also\s+)", "", p, flags=re.IGNORECASE).strip()
            if p:
                cleaned_and.append(p)
        if len(cleaned_and) > 1:
            return {"all": [_parse_condition(p, depth + 1) for p in cleaned_and]}

        or_parts = _split_top_level(s, r"\s+or\s+(?!more\b|less\b|null\b)")
        if len(or_parts) > 1:
            return {"any": [_parse_condition(p, depth + 1) for p in or_parts]}
    else:
        # Only split on explicit " and " outside list expressions
        and_parts = _split_top_level(s, r"\s+and\s+")
        if len(and_parts) > 1:
            return {"all": [_parse_condition(p, depth + 1) for p in and_parts]}

    return _parse_leaf(s)


def compile_rule_text(rule_obj: Dict[str, Any]) -> Dict[str, Any]:
    text = rule_obj.get("text", "")
    if not isinstance(text, str) or not text.strip():
        raise CompilationError("Empty or non-string rule text")

    body, stop_flag = _extract_stop_flag(text.strip())
    masked_body = _mask_protected(body)

    # Pattern A: Condition-first ("If <cond>, [then] decline/hold/approve it ...")
    if re.match(r"^(?:if|when)\s+", body, flags=re.IGNORECASE):
        m_split = re.search(
            r"(?:,\s*(?:then\s+)?|\s+then\s+)(?=(?:decline|hold|approve)\s+it\b)",
            masked_body,
            flags=re.IGNORECASE,
        )
        if not m_split:
            raise CompilationError(f"Could not find outcome clause in rule: {text}")
        cond_str = body[: m_split.start()].strip()
        outcome_str = body[m_split.end() :].strip()
    # Pattern B: Outcome-first ("Decline/Hold/Approve it ... when/if <cond>")
    elif re.match(r"^(?:decline|hold|approve)\s+it\b", body, flags=re.IGNORECASE):
        m_split = re.search(r"\s+(?:when|if)\s+", masked_body, flags=re.IGNORECASE)
        if not m_split:
            raise CompilationError(f"Could not find condition clause in rule: {text}")
        outcome_str = body[: m_split.start()].strip()
        cond_str = body[m_split.end() :].strip()
    else:
        raise CompilationError(f"Unrecognized rule sentence layout: {text}")

    when_ast = _parse_condition(cond_str)
    then_obj = _parse_outcome(outcome_str)

    return {
        "id": rule_obj["id"],
        "priority": rule_obj["priority"],
        "enabled": rule_obj["enabled"],
        "when": when_ast,
        "then": then_obj,
        "stop": stop_flag,
    }


def compile_ruleset(ruleset: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(ruleset, dict) or not isinstance(ruleset.get("rules"), list):
        raise CompilationError("Invalid ruleset object")

    compiled_rules = []
    for r in ruleset["rules"]:
        if not isinstance(r, dict):
            raise CompilationError("Rule entry must be an object")
        if not r.get("enabled", False):
            continue
        compiled_rules.append(compile_rule_text(r))

    # Deterministic order: priority ascending, then id ascending code-point order
    compiled_rules.sort(key=lambda x: (x["priority"], x["id"]))
    return {
        "version": ruleset.get("version", ""),
        "default": ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"}),
        "rules": compiled_rules,
    }


def collect_referenced_facts(compiled_ruleset: Dict[str, Any]) -> List[str]:
    """Return ordered unique non-event.*, valid Keyword Table facts read by enabled rules."""
    seen = set()
    ordered: List[str] = []

    def walk(node: Dict[str, Any]):
        if "fact" in node:
            f = node["fact"]
            if not f.startswith("event.") and f in VALID_FACTS and f not in seen:
                seen.add(f)
                ordered.append(f)
        elif "all" in node:
            for c in node["all"]:
                walk(c)
        elif "any" in node:
            for c in node["any"]:
                walk(c)
        elif "not" in node:
            walk(node["not"])

    for r in compiled_ruleset.get("rules", []):
        walk(r["when"])
    return ordered


def _is_json_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _strict_eq(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return False
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if _is_json_number(a) and _is_json_number(b):
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    return False


def eval_condition(node: Dict[str, Any], facts: Dict[str, Any]) -> bool:
    if "all" in node:
        return all(eval_condition(c, facts) for c in node["all"])
    if "any" in node:
        return any(eval_condition(c, facts) for c in node["any"])
    if "not" in node:
        return not eval_condition(node["not"], facts)

    fact_name = node["fact"]
    op = node["op"]
    target = node["value"]
    val = facts.get(fact_name, None)

    if op == "is_missing":
        return val is None

    # Missing, null, or undefined keyword always evaluates to False for all other operators
    if val is None or fact_name not in VALID_FACTS:
        return False

    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_json_number(val) and _is_json_number(target)):
            return False
        if op == "gt":
            return val > target
        if op == "gte":
            return val >= target
        if op == "lt":
            return val < target
        if op == "lte":
            return val <= target

    if op == "eq":
        return _strict_eq(val, target)

    if op == "neq":
        if target is None:
            return False
        if (isinstance(val, bool) != isinstance(target, bool)) or (
            _is_json_number(val) != _is_json_number(target)
        ) or (isinstance(val, str) != isinstance(target, str)):
            return False
        return not _strict_eq(val, target)

    if op == "in":
        if not isinstance(target, list):
            return False
        return any(_strict_eq(val, item) for item in target)

    if op == "not_in":
        if not isinstance(target, list):
            return False
        return all(not _strict_eq(val, item) for item in target)

    if op == "contains_any":
        if not isinstance(val, str) or not isinstance(target, list):
            return False
        haystack = _nfc_lower(val)
        for item in target:
            if isinstance(item, str):
                needle = _nfc_lower(item)
                if needle == "" or needle in haystack:
                    return True
        return False

    return False