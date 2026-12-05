"""Independent Addendum B pricing and accounting oracle (A14).

Written from the organizer text of "Addendum B - Promo codes, transfers, seats and fees"
section 2 only. It does not import or mirror any Gatehouse application code.
Integer arithmetic throughout; Python 3.9+; stdlib only.

Run `python3 oracle.py` to execute the worked examples as self-checks.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional


def tax_for(price_paid_cents: int, fee_cents: int, tax_rate_bps: int) -> int:
    """(price_paid + fee) * bps / 10,000 rounded to nearest cent, halves up (all inputs >= 0)."""
    numerator = (price_paid_cents + fee_cents) * tax_rate_bps
    return (numerator + 5_000) // 10_000


def discount_for(price_cents: int, promo: Optional[dict], eligible: bool) -> int:
    """Per-ticket discount. percent: floor(price*value/100); amount: min(value, price)."""
    if promo is None or not eligible:
        return 0
    if promo["discount_type"] == "percent":
        return (price_cents * promo["discount_value"]) // 100
    if promo["discount_type"] == "amount":
        return min(promo["discount_value"], price_cents)
    raise ValueError("unknown discount_type")


@dataclass
class Ticket:
    ticket_type: str
    price_cents: int          # list price at order creation
    discount_cents: int
    price_paid_cents: int
    fee_cents: int
    tax_cents: int
    seat: Optional[str] = None
    status: str = "valid"     # valid | checked_in | void
    refunded_cents: int = 0   # meaningful once void

    @property
    def charged_cents(self) -> int:
        return self.price_paid_cents + self.fee_cents + self.tax_cents


@dataclass
class Order:
    tickets: List[Ticket]
    status: str = "pending"

    @property
    def subtotal_cents(self) -> int:
        return sum(t.price_cents for t in self.tickets)

    @property
    def discount_cents(self) -> int:
        return sum(t.discount_cents for t in self.tickets)

    @property
    def fees_cents(self) -> int:
        return sum(t.fee_cents for t in self.tickets)

    @property
    def tax_cents(self) -> int:
        return sum(t.tax_cents for t in self.tickets)

    @property
    def total_cents(self) -> int:
        total = self.subtotal_cents - self.discount_cents + self.fees_cents + self.tax_cents
        assert total == sum(t.charged_cents for t in self.tickets)
        return total

    @property
    def is_free(self) -> bool:
        return self.total_cents == 0

    def as_api(self) -> Dict[str, int]:
        return {
            "subtotal_cents": self.subtotal_cents,
            "discount_cents": self.discount_cents,
            "fees_cents": self.fees_cents,
            "tax_cents": self.tax_cents,
            "total_cents": self.total_cents,
        }


def price_order(lines: List[dict], ticket_types: Dict[str, dict], tax_rate_bps: int,
                promo: Optional[dict] = None) -> Order:
    """lines: [{"ticket_type": name, "quantity": n} | {"ticket_type": name, "seats": [...]}].
    ticket_types: name -> {"price_cents", "fee_cents"}.
    promo: {"discount_type", "discount_value", "ticket_types": [names] or None/[] for all}.
    """
    eligible_names = None
    if promo is not None and promo.get("ticket_types"):
        eligible_names = set(promo["ticket_types"])
    tickets = []
    for line in lines:
        tt = ticket_types[line["ticket_type"]]
        seats = line.get("seats") or [None] * line["quantity"]
        for seat in seats:
            eligible = eligible_names is None or line["ticket_type"] in eligible_names
            d = discount_for(tt["price_cents"], promo, eligible)
            paid = tt["price_cents"] - d
            fee = tt.get("fee_cents", 0)
            tickets.append(Ticket(line["ticket_type"], tt["price_cents"], d, paid, fee,
                                  tax_for(paid, fee, tax_rate_bps), seat))
    order = Order(tickets)
    if order.is_free:
        order.status = "paid"
    return order


def ordinary_refund(order: Order, indexes: List[int]) -> int:
    """Owner refund: price_paid + tax per ticket; fees retained. Returns refund amount_cents."""
    amount = 0
    for i in indexes:
        t = order.tickets[i]
        assert t.status == "valid", "void -> already_refunded, checked_in -> ticket_checked_in"
        t.status = "void"
        t.refunded_cents = t.price_paid_cents + t.tax_cents
        amount += t.refunded_cents
    _settle_status(order)
    return amount


def cancel_event_refund(order: Order) -> int:
    """Event cancellation: every ticket not already void (checked-in included) is voided and
    refunded price_paid + fee + tax if the order was paid. Interpretation (AMB-01): tickets
    already voided by an earlier ordinary refund are untouched, so their fee stays retained."""
    amount = 0
    was_paid = order.status in ("paid", "partially_refunded")
    for t in order.tickets:
        if t.status == "void":
            continue
        t.status = "void"
        t.refunded_cents = t.charged_cents if was_paid else 0
        amount += t.refunded_cents
    if order.status == "pending":
        order.status = "cancelled"
    else:
        _settle_status(order)
    return amount


def _settle_status(order: Order) -> None:
    if all(t.status == "void" for t in order.tickets):
        order.status = "refunded"
    elif any(t.status == "void" for t in order.tickets):
        order.status = "partially_refunded"


def ledger_summary(orders: List[Order]) -> Dict[str, int]:
    """gross = totals of every order ever paid (free orders write no entry, total 0);
    refunded = sum of refunded_cents over void tickets; fees/tax = charged minus refunded."""
    paid_orders = [o for o in orders if o.status in ("paid", "partially_refunded", "refunded")]
    gross = sum(o.total_cents for o in paid_orders)
    tickets = [t for o in paid_orders for t in o.tickets]
    refunded = sum(t.refunded_cents for t in tickets if t.status == "void")
    fees_charged = sum(t.fee_cents for t in tickets)
    tax_charged = sum(t.tax_cents for t in tickets)
    fees_refunded = 0
    tax_refunded = 0
    for t in tickets:
        if t.status != "void" or t.refunded_cents == 0:
            continue
        # refunded_cents is either paid+tax (ordinary) or paid+fee+tax (cancellation)
        tax_refunded += t.tax_cents
        if t.refunded_cents == t.charged_cents and t.fee_cents:
            fees_refunded += t.fee_cents
    return {
        "gross_cents": gross,
        "refunded_cents": refunded,
        "net_cents": gross - refunded,
        "fees_cents": fees_charged - fees_refunded,
        "tax_cents": tax_charged - tax_refunded,
    }


# ---------------------------------------------------------------------------
# Worked examples (independently hand-calculated; comments show the arithmetic)
# ---------------------------------------------------------------------------

EXAMPLES = []


def example(fn):
    EXAMPLES.append(fn)
    return fn


@example
def ex01_mixed_types_percent_fee_tax():
    # GA 2500 +350 fee, VIP 9999 +500 fee, 13% tax, 15% on all types; 2 GA + 1 VIP.
    # GA: d=floor(375.0)=375 paid=2125 tax=(2475*1300+5000)//10000=322 (321.75)
    # VIP: d=floor(1499.85)=1499 paid=8500 tax=9000*0.13=1170 exactly
    tts = {"GA": {"price_cents": 2500, "fee_cents": 350}, "VIP": {"price_cents": 9999, "fee_cents": 500}}
    o = price_order([{"ticket_type": "GA", "quantity": 2}, {"ticket_type": "VIP", "quantity": 1}], tts, 1300,
                    {"discount_type": "percent", "discount_value": 15})
    assert o.as_api() == {"subtotal_cents": 14999, "discount_cents": 2249, "fees_cents": 1200,
                          "tax_cents": 1814, "total_cents": 15764}, o.as_api()
    assert [t.tax_cents for t in o.tickets] == [322, 322, 1170]


@example
def ex02_half_up_boundaries_per_ticket():
    # 25 at 10% = 2.5 -> 3 (banker's would give 2); 50 at 13% = 6.5 -> 7; 4 at 10% = 0.4 -> 0
    assert tax_for(25, 0, 1000) == 3
    assert tax_for(50, 0, 1300) == 7
    assert tax_for(4, 0, 1000) == 0
    assert tax_for(0, 0, 2500) == 0
    # per-ticket rounding: 3 x (5 at 10% = 0.5 -> 1) = 3, not round(1.5) = 2 at order level
    o = price_order([{"ticket_type": "T", "quantity": 3}], {"T": {"price_cents": 5, "fee_cents": 0}}, 1000)
    assert o.tax_cents == 3 and o.total_cents == 18


@example
def ex03_amount_discount_capped_fee_not_free():
    # price 1000, amount 1500 -> discount 1000, paid 0; fee 200 untaxed? no: tax on paid+fee = 200*13% = 26
    o = price_order([{"ticket_type": "T", "quantity": 1}], {"T": {"price_cents": 1000, "fee_cents": 200}}, 1300,
                    {"discount_type": "amount", "discount_value": 1500})
    assert o.as_api() == {"subtotal_cents": 1000, "discount_cents": 1000, "fees_cents": 200,
                          "tax_cents": 26, "total_cents": 226}
    assert not o.is_free and o.status == "pending"


@example
def ex04_percent_floor_and_eligibility():
    # 33% of 999 = 329.67 -> 329; code only for VIP so GA (1000) undiscounted. no fees, no tax.
    tts = {"GA": {"price_cents": 1000}, "VIP": {"price_cents": 999}}
    o = price_order([{"ticket_type": "GA", "quantity": 1}, {"ticket_type": "VIP", "quantity": 2}], tts, 0,
                    {"discount_type": "percent", "discount_value": 33, "ticket_types": ["VIP"]})
    assert o.as_api() == {"subtotal_cents": 2998, "discount_cents": 658, "fees_cents": 0,
                          "tax_cents": 0, "total_cents": 2340}


@example
def ex05_zero_price_cases():
    # price 0 fee 0 tax 13% -> free, paid at creation; price 0 fee 100 -> 100 + 13 tax, not free
    free = price_order([{"ticket_type": "F", "quantity": 2}], {"F": {"price_cents": 0, "fee_cents": 0}}, 1300)
    assert free.is_free and free.status == "paid" and free.total_cents == 0
    feeonly = price_order([{"ticket_type": "F", "quantity": 1}], {"F": {"price_cents": 0, "fee_cents": 100}}, 1300)
    assert feeonly.total_cents == 113 and feeonly.status == "pending"
    # 100% discount with no fee -> free
    full = price_order([{"ticket_type": "T", "quantity": 1}], {"T": {"price_cents": 4000}}, 1300,
                       {"discount_type": "percent", "discount_value": 100})
    assert full.is_free and full.discount_cents == 4000


@example
def ex06_refund_then_cancellation_ledger():
    # 2 tickets: price 5000 fee 250 tax 13%, 10% promo. paid=4500 tax=(4750*0.13)=617.5 -> 618
    tts = {"T": {"price_cents": 5000, "fee_cents": 250}}
    o = price_order([{"ticket_type": "T", "quantity": 2}], tts, 1300, {"discount_type": "percent", "discount_value": 10})
    assert [t.tax_cents for t in o.tickets] == [618, 618]
    assert o.total_cents == 2 * (4500 + 250 + 618) == 10736
    o.status = "paid"
    assert ordinary_refund(o, [0]) == 4500 + 618 == 5118          # fee 250 retained
    assert o.status == "partially_refunded"
    s1 = ledger_summary([o])
    assert s1 == {"gross_cents": 10736, "refunded_cents": 5118, "net_cents": 5618,
                  "fees_cents": 500, "tax_cents": 618}, s1
    assert cancel_event_refund(o) == 4500 + 250 + 618 == 5368     # fee included on cancellation
    assert o.status == "refunded"
    s2 = ledger_summary([o])
    assert s2 == {"gross_cents": 10736, "refunded_cents": 10486, "net_cents": 250,
                  "fees_cents": 250, "tax_cents": 0}, s2


@example
def ex07_complimentary_and_checked_in_cancellation():
    # Checked-in paid ticket is still refunded in full on cancellation; comp ticket refunds 0.
    tts = {"T": {"price_cents": 1999, "fee_cents": 1}}
    o = price_order([{"ticket_type": "T", "quantity": 1}], tts, 2500)   # tax=(2000*0.25)=500
    assert o.total_cents == 2500
    o.status = "paid"
    o.tickets[0].status = "checked_in"
    comp = Order([Ticket("T", 0, 0, 0, 0, 0)], status="comp")
    assert cancel_event_refund(o) == 2500
    assert cancel_event_refund(comp) == 0
    assert ledger_summary([o]) == {"gross_cents": 2500, "refunded_cents": 2500, "net_cents": 0,
                                   "fees_cents": 0, "tax_cents": 0}


@example
def ex08_seated_mixed_order():
    # seats A1,A2 at 7500 fee 300; GA x1 at 2000 fee 0; 13% tax; amount 1000 off seated type only
    tts = {"Seat": {"price_cents": 7500, "fee_cents": 300}, "GA": {"price_cents": 2000, "fee_cents": 0}}
    o = price_order([{"ticket_type": "Seat", "seats": ["A1", "A2"]}, {"ticket_type": "GA", "quantity": 1}], tts, 1300,
                    {"discount_type": "amount", "discount_value": 1000, "ticket_types": ["Seat"]})
    # Seat: paid 6500, tax (6800*0.13)=884; GA: paid 2000, tax 260
    assert [t.tax_cents for t in o.tickets] == [884, 884, 260]
    assert o.as_api() == {"subtotal_cents": 17000, "discount_cents": 2000, "fees_cents": 600,
                          "tax_cents": 2028, "total_cents": 17628}
    assert [t.seat for t in o.tickets] == ["A1", "A2", None]


@example
def ex09_one_cent_tickets():
    # 1c at 25%: tax 0.25 -> 0. 1c + 1c fee at 25%: 0.5 -> 1 (half up). 50% of 1c = floor(0.5) = 0 discount.
    assert tax_for(1, 0, 2500) == 0
    assert tax_for(1, 1, 2500) == 1
    assert discount_for(1, {"discount_type": "percent", "discount_value": 50}, True) == 0
    assert discount_for(1, {"discount_type": "percent", "discount_value": 100}, True) == 1
    o = price_order([{"ticket_type": "P", "quantity": 4}], {"P": {"price_cents": 1, "fee_cents": 1}}, 2500)
    assert o.as_api() == {"subtotal_cents": 4, "discount_cents": 0, "fees_cents": 4, "tax_cents": 4, "total_cents": 12}


@example
def ex10_hundred_percent_with_fee_is_not_free():
    # 100% off 4000 with fee 150 at 13%: paid 0, tax 150*0.13 = 19.5 -> 20; total 170; refund returns 0 + 20.
    o = price_order([{"ticket_type": "T", "quantity": 1}], {"T": {"price_cents": 4000, "fee_cents": 150}}, 1300,
                    {"discount_type": "percent", "discount_value": 100})
    assert o.as_api() == {"subtotal_cents": 4000, "discount_cents": 4000, "fees_cents": 150,
                          "tax_cents": 20, "total_cents": 170} and not o.is_free
    o.status = "paid"
    assert ordinary_refund(o, [0]) == 20
    assert ledger_summary([o]) == {"gross_cents": 170, "refunded_cents": 20, "net_cents": 150,
                                   "fees_cents": 150, "tax_cents": 0}


@example
def ex11_config_change_after_order_uses_stored_values():
    # Order at price 3000 fee 200 tax 10% with 10% off: per ticket 2700 + 200 + 290 = 3190, x2 = 6380.
    # Re-pricing the same lines at price 9000 fee 0 tax 25% without the code would give 2 x 11250 = 22500.
    tts_old = {"T": {"price_cents": 3000, "fee_cents": 200}}
    before = price_order([{"ticket_type": "T", "quantity": 2}], tts_old, 1000,
                         {"discount_type": "percent", "discount_value": 10})
    after = price_order([{"ticket_type": "T", "quantity": 2}], {"T": {"price_cents": 9000, "fee_cents": 0}}, 2500)
    assert before.total_cents == 6380 and after.total_cents == 22500
    before.status = "paid"
    assert ordinary_refund(before, [1]) == 2700 + 290   # refunds use the stored snapshot, never current config


@example
def ex12_multi_quantity_partial_refunds_mixed_eligibility():
    # A: 1234 + 99 fee at 8.75%, eligible for 500 off; B: 800 no fee, ineligible. Order 3A + 2B.
    # A: paid 734, tax (833 * 875 + 5000) // 10000 = 73 (72.89); B: tax (800*875+5000)//10000 = 70 (70.0)
    tts = {"A": {"price_cents": 1234, "fee_cents": 99}, "B": {"price_cents": 800, "fee_cents": 0}}
    o = price_order([{"ticket_type": "A", "quantity": 3}, {"ticket_type": "B", "quantity": 2}], tts, 875,
                    {"discount_type": "amount", "discount_value": 500, "ticket_types": ["A"]})
    assert [t.tax_cents for t in o.tickets] == [73, 73, 73, 70, 70]
    assert o.as_api() == {"subtotal_cents": 5302, "discount_cents": 1500, "fees_cents": 297,
                          "tax_cents": 359, "total_cents": 4458}
    o.status = "paid"
    assert ordinary_refund(o, [0, 3]) == (734 + 73) + (800 + 70) == 1677
    assert o.status == "partially_refunded"
    assert cancel_event_refund(o) == 2 * (734 + 99 + 73) + (800 + 70) == 2682
    assert ledger_summary([o]) == {"gross_cents": 4458, "refunded_cents": 4359, "net_cents": 99,
                                   "fees_cents": 99, "tax_cents": 0}


@example
def ex13_suite_constants():
    # Values hard-coded in a14_acceptance.py, recomputed here so a typo there is caught offline.
    assert tax_for(4000, 250, 1300) == 553                     # B04-02 / B04-11
    assert tax_for(2500, 150, 500) == 133                      # S3
    assert tax_for(6000, 400, 1300) == 832                     # S1 / Q01
    assert tax_for(2700, 200, 1000) == 290                     # Q02
    assert tax_for(9000, 0, 2500) == 2250                      # Q02 re-priced
    assert tax_for(1500, 100, 1300) == 208                     # C03
    assert tax_for(2125, 350, 1300) == 322                     # C04
    assert tax_for(2000, 100, 1000) == 210                     # B03-12
    assert tax_for(2100, 0, 1300) == 273 and tax_for(5000, 900, 2000) == 1180   # B01-07
    assert tax_for(0, 100, 1300) == 13                         # B01-06
    assert tax_for(1999, 1, 2500) == 500                       # B01-11
    assert tax_for(900, 100, 1000) == 100 and tax_for(1000, 100, 1000) == 110   # S5


def main() -> int:
    failed = 0
    for fn in EXAMPLES:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {fn.__name__}: {exc}")
    print(f"{len(EXAMPLES) - failed}/{len(EXAMPLES)} oracle examples passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
