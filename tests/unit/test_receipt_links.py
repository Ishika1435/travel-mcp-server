"""v0.10.1: booking, change and cancellation replies end with a short Receipts block (one
name and link per item); everything above it is unchanged."""

from __future__ import annotations

import pytest

from receipts import brief

PAGE = "https://receipts-mcp.onrender.com/receipt/rc_"


@pytest.mark.parametrize("kind,what,name", [
    ("train", "Pune–Agra Mail 22580, 3AC (AC 3-tier) from Pune to Agra for 2 passenger(s)",
     "Train 22580"),
    ("flight", "Deccan Skylines DS4197 from Pune to Agra for 2 passenger(s)", "Flight DS4197"),
    ("bus", "Royal Cruiser AC sleeper bus from Pune to Agra for 2 passenger(s)",
     "Bus, Pune to Agra"),
    ("cab", "Sedan cab, Pune to Agra (per car, up to 4 travellers) for 1 car(s)",
     "Cab, Pune to Agra"),
    ("cab", "SUV cab rental in Agra, 8 hours / 80 km (per car, up to 6 travellers) for 1 car(s)",
     "Cab rental, Agra (8 h)"),
    ("cab", "Sedan cab ride within Agra, up to 20 km (per car, up to 4 travellers) for 1 car(s)",
     "Cab ride, Agra"),
    ("stay", "Cedar Hostel Tokyo for 3 night(s), 2 bed(s)", "Tokyo hostel"),
    ("stay", "Azure Resort & Spa Goa for 2 night(s), 1 room(s)", "Goa resort"),
    ("stay", "Willow Palace New Delhi for 2 night(s), 1 room(s)", "New Delhi hotel"),
    ("activity", "Private car, NRT airport to central Tokyo (per car, up to 3 travellers) for "
                 "1 car(s)", "Cab, airport to city"),
    ("activity", "Shared shuttle, central Tokyo to NRT airport for 2 participant(s)",
     "Shuttle, city to airport"),
    ("activity", "Taj Mahal sunrise visit for 2 participant(s)", "Taj Mahal sunrise visit"),
])
def test_short_names(kind, what, name):
    assert brief.short_name(kind, what) == name


def _booked(kind, what, n):
    return {"booking_id": f"bk_{n}", "kind": kind, "what": what, "starts": "29 Dec",
            "ends": "30 Dec", "status": "confirmed", "price": "₹1,000"}


def test_book_item_reply_ends_with_one_receipt_line_and_keeps_the_rest():
    out = {"ok": True, "duplicate": False, "trip_total": "₹1,000", "remaining_budget": "₹9,000",
           "booking": _booked("train", "Pune–Agra Mail 22580, 3AC (AC 3-tier) from Pune to "
                                       "Agra for 2 passenger(s)", 1),
           "receipt": {"receipt_id": "rc_1", "seq": 2, "page": PAGE + "1"}}
    s = brief.book_step2(out)["summary"].splitlines()
    assert s[-2:] == ["Receipts", f"- Train 22580: {PAGE}1"]
    assert s[0].startswith("**Booked**") and s[1].startswith("- Pune–Agra Mail 22580")
    assert all(PAGE not in line for line in s[1:3])  # no links in the item lines


def test_book_trip_and_cancel_trip_list_every_item_once():
    items = [{"kind": "train", "what": "X Mail 22580, 3AC (AC 3-tier) from Pune to Agra for 2 "
                                       "passenger(s)", "starts": "29 Dec", "price": "₹3,190",
              "receipt_id": "rc_1", "page": PAGE + "1", "refund": "₹3,190"},
             {"kind": "cab", "what": "Sedan cab rental in Agra, 4 hours / 40 km (per car, up to "
                                     "4 travellers) for 1 car(s)", "starts": "30 Dec",
              "price": "₹1,600", "receipt_id": "rc_2", "page": PAGE + "2", "refund": "₹1,600"}]
    base = {"ok": True, "items": items, "message": "Done.", "trip_total": "₹0",
            "remaining_budget": "₹50,000", "total_refund": "₹4,790"}
    booked = brief.book_trip({**base, "status": "confirmed"})["summary"].splitlines()
    cancelled = brief.cancel_trip({**base, "status": "cancelled"})["summary"].splitlines()
    for s in (booked, cancelled):
        assert s[-3:] == ["Receipts", f"- Train 22580: {PAGE}1",
                          f"- Cab rental, Agra (4 h): {PAGE}2"]
        assert all(PAGE not in line for line in s[:-3])  # links only in the block


def test_change_and_cancel_replies_end_with_the_receipt():
    out = {"ok": True, "message": "Cancelled X.", "refund": "₹3,190", "trip_total": "₹0",
           "remaining_budget": "₹50,000",
           "booking": _booked("bus", "Royal Cruiser AC sleeper bus from Pune to Agra for 2 "
                                     "passenger(s)", 2),
           "receipt": {"receipt_id": "rc_3", "seq": 3, "page": PAGE + "3"}}
    b = brief.approve(out)
    assert b["summary"].splitlines()[-2:] == ["Receipts", f"- Bus, Pune to Agra: {PAGE}3"]
    assert "Receipts block" in b["next_step"]


def test_previews_and_searches_have_no_receipts_block():
    p = brief.preview({"ok": True, "summary": "Cancel X.", "action": "cancel"})
    assert "Receipts" not in p["summary"]
