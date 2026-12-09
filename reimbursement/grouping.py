"""Suggest conservative reimbursement groups from the batch's loose attachments."""

from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from unicodedata import normalize

from .exporter import has_combined_pdf_recognition
from .field_suggestions import suggest_expense_fields, suggest_expense_title
from .models import KINDS, MAX_CENTS, Attachment, money, voucher_total_cents


_MAIN_TYPES = ("发票", "车票", "订单")
_COMPLEMENT_PAIRS = (
    ("发票", "行程单"), ("发票", "订单"), ("发票", "支付记录"),
    ("发票", "水单"), ("发票", "运单明细"), ("发票", "发票核验"),
    ("车票", "支付记录"), ("订单", "支付记录"),
)
_COMPANION_TYPES = {
    kind: tuple(right if kind == left else left for left, right in _COMPLEMENT_PAIRS if kind in (left, right))
    for kind in KINDS
}


@dataclass(frozen=True, slots=True)
class GroupSuggestion:
    attachments: tuple[Attachment, ...]
    title: str
    date: str
    date_source: str
    amount_cents: int | None
    kind: str
    category: str
    reason: str
    warnings: tuple[str, ...]

    @property
    def default_selected(self) -> bool:
        return not self.warnings


@dataclass(frozen=True, slots=True)
class GroupingResult:
    scanned_count: int
    suggestions: tuple[GroupSuggestion, ...]
    ungrouped: tuple[Attachment, ...]
    ungrouped_warnings: dict[int, str]
    duplicate_attachment_ids: frozenset[int] = frozenset()


def _identifier(value: object) -> str:
    return "".join(normalize("NFKC", value).split()).upper() if isinstance(value, str) else ""


def _filled_attachment(item: Attachment, *, combined: bool) -> Attachment:
    recorded = item.recognition or {}
    kind = item.kind or ("发票" if combined else recorded.get("kind")) or ""
    amounts = (item.amount_cents, recorded.get("total_cents"), recorded.get("paid_cents"), recorded.get("charged_cents"))
    amount = next((cents for cents in amounts if type(cents) is int and 0 <= cents <= MAX_CENTS), None)
    invoice = _identifier(item.invoice_number) or _identifier(recorded.get("invoice_number"))
    return replace(item, kind=kind, amount_cents=amount, invoice_number=invoice)


def _anchors(item: Attachment) -> tuple[tuple[str, str], ...]:
    order = _identifier((item.recognition or {}).get("order_number"))
    return tuple((label, value) for label, value in (("发票号码", item.invoice_number), ("订单号", order)) if value)


def _is_main(item: Attachment, combined: set[int]) -> bool:
    return item.id in combined or (item.amount_role != "supporting" and item.kind in _MAIN_TYPES)


def _strong_groups(
    items: tuple[Attachment, ...], duplicates: dict[int, str],
) -> Iterable[tuple[tuple[Attachment, ...], str]]:
    by_anchor = defaultdict(list)
    for item in items:
        for label, value in _anchors(item):
            # Keep potentially duplicated split pages separate from the combined document.
            by_anchor[item.batch_id, item.category, item.id in duplicates, label, value].append(item.id)

    parents = {item.id: item.id for item in items}

    def root(item_id):
        while parents[item_id] != item_id:
            parents[item_id] = parents[parents[item_id]]
            item_id = parents[item_id]
        return item_id

    for matches in by_anchor.values():
        first = root(matches[0])
        for item_id in matches[1:]:
            parents[root(item_id)] = first

    by_root = defaultdict(list)
    for item in items:
        by_root[root(item.id)].append(item)
    reasons = defaultdict(set)
    for (_batch_id, _category, _duplicate, label, _value), matches in by_anchor.items():
        if len(matches) > 1:
            reasons[root(matches[0])].add(label)
    for group_id, members in by_root.items():
        if len(members) > 1:
            yield tuple(members), "共享" + "、".join(sorted(reasons[group_id]))


def _companions(items: Iterable[Attachment]) -> dict[str, list[Attachment]]:
    by_kind = defaultdict(list)
    for item in items:
        by_kind[item.kind].append(item)
    return by_kind


def _can_pair(first: Attachment, second: Attachment) -> bool:
    # An order is a supporting receipt alongside an invoice, but can itself start a pair with a payment.
    pair = (first, second) if (first.kind, second.kind) in _COMPLEMENT_PAIRS else (second, first)
    return pair[0].amount_role != "supporting"


def _possible_partners(item: Attachment, by_kind: dict[str, list[Attachment]]) -> Iterable[Attachment]:
    for kind in _COMPANION_TYPES.get(item.kind, ()):
        for candidate in by_kind.get(kind, ()):
            if _can_pair(item, candidate):
                yield candidate


def _unique_pairs(items: list[Attachment]) -> Iterable[tuple[Attachment, Attachment]]:
    by_kind = _companions(items)
    partners = {}
    for item in items:
        matches = iter(_possible_partners(item, by_kind))
        candidate = next(matches, None)
        if candidate is not None and next(matches, None) is None:
            partners[item.id] = candidate
    for item in items:
        partner = partners.get(item.id)
        if partner is not None and item.id < partner.id and partners.get(partner.id) == item:
            yield (item, partner) if (item.kind, partner.kind) in _COMPLEMENT_PAIRS else (partner, item)


def _pairing_reason(cents: int, pair: tuple[Attachment, Attachment], date: str = "") -> str:
    day = f"、同日期 {date}" if date else ""
    return f"同金额 ¥{money(cents)}{day}，{pair[0].kind}与{pair[1].kind}配对"


def _suggestion(
    items: tuple[Attachment, ...], combined: set[int], reason: str, alerts: dict[int, str],
) -> GroupSuggestion:
    title = suggest_expense_title(items)
    fields = suggest_expense_fields(items, title=title)
    primary = next(item for item in items if _is_main(item, combined))
    title = title or fields.kind or "待核对项目"
    warnings = list(dict.fromkeys(alerts[item.id] for item in items if item.id in alerts))
    if fields.conflicting_dates:
        warnings.append("附件日期不一致，请核对 " + "、".join(fields.conflicting_dates))
    invoice_amounts = defaultdict(set)
    for item in items:
        if item.kind == "发票" and item.amount_role != "supporting" and item.invoice_number and item.amount_cents is not None:
            invoice_amounts[item.invoice_number].add(item.amount_cents)
    if any(len(amounts) > 1 for amounts in invoice_amounts.values()):
        warnings.append("同一发票号码识别到不同金额，请核对")
    return GroupSuggestion(
        items, title, fields.date, fields.date_source, voucher_total_cents(items), fields.kind, primary.category,
        reason, tuple(warnings),
    )


def suggest_groups(
    attachments: Iterable[Attachment], *, combined_pdf_ids: Collection[int] = (),
) -> GroupingResult:
    """Produce suggestions without changing attachment ownership or reading files."""
    combined = set(combined_pdf_ids)
    sources = sorted(attachments, key=lambda item: item.id)
    combined.update(item.id for item in sources if has_combined_pdf_recognition(item))
    candidates = tuple(
        _filled_attachment(item, combined=item.id in combined) for item in sources
        if item.expense_id is None and item.trip_id is None
    )
    # Previously attached combined documents remain references for duplicate warnings only.
    combined_items = [_filled_attachment(item, combined=True) for item in sources
                      if item.id in combined and item.trip_id is None]
    combined_amounts = {(item.batch_id, item.amount_cents) for item in combined_items if item.amount_cents is not None}
    combined_anchors = {(item.batch_id, *anchor) for item in combined_items for anchor in _anchors(item)}
    duplicates = {}
    for item in candidates:
        if item.id in combined or item.kind not in ("发票", "行程单"):
            continue
        if (item.batch_id, item.amount_cents) in combined_amounts:
            duplicates[item.id] = f"同金额 ¥{money(item.amount_cents)}，疑似与已有合并件重复"
        elif any((item.batch_id, *anchor) in combined_anchors for anchor in _anchors(item)):
            duplicates[item.id] = "匹配已有合并件的凭证号码，疑似重复"

    suggestions = []
    grouped = set()
    alerts = dict(duplicates)

    def add(items, reason):
        suggestions.append(_suggestion(items, combined, reason, alerts))
        grouped.update(item.id for item in items)

    for items, reason in _strong_groups(candidates, duplicates):
        if any(_is_main(item, combined) for item in items):
            add(items, reason)

    by_amount = defaultdict(list)
    for item in candidates:
        if item.id not in grouped and item.id not in combined and item.amount_cents is not None:
            by_amount[item.batch_id, item.category, item.amount_cents].append(item)

    for (_batch_id, _category, cents), items in by_amount.items():
        for pair in _unique_pairs(items):
            add(pair, _pairing_reason(cents, pair))

        by_day = defaultdict(list)
        for item in items:
            if item.id not in grouped and (day := suggest_expense_fields((item,)).date):
                by_day[day].append(item)
        for day, same_day in by_day.items():
            for pair in _unique_pairs(same_day):
                add(pair, _pairing_reason(cents, pair, day))

        remaining = [item for item in items if item.id not in grouped]
        by_kind = _companions(remaining)
        for item in remaining:
            if next(iter(_possible_partners(item, by_kind)), None) is not None:
                warning = f"同金额 ¥{money(cents)} 有多笔候选，请人工核对配对"
                alerts[item.id] = f"{alerts[item.id]}；{warning}" if item.id in alerts else warning

    for item in candidates:
        if item.id not in grouped and _is_main(item, combined):
            add((item,), "已有合并件" if item.id in combined else f"单份{item.kind}独立成项")

    ungrouped = tuple(item for item in candidates if item.id not in grouped)
    suggestions.sort(key=lambda suggestion: min(item.id for item in suggestion.attachments))
    return GroupingResult(len(candidates), tuple(suggestions), ungrouped,
                          {item.id: alerts[item.id] for item in ungrouped if item.id in alerts},
                          frozenset(duplicates))
