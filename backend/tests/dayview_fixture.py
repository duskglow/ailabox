"""The invented day of design/day-view.md §11, as messages and the records a model would
have made for them. Everything is under .example; times are local hours on that day."""

from __future__ import annotations

from typing import Any

ME = "me@home.example"

# (key, local hour, sender, subject, record fields). status defaults to "classified".
DAY: list[tuple[str, float, str, str, dict[str, Any]]] = [
    ("note1", 7.0, ME, "Test", {"status": "self"}),
    ("note2", 7.1, ME, "fifth test", {"status": "self"}),
    ("note3", 7.2, ME, "test", {"status": "self"}),
    *[
        (f"match{i}", 8 + i / 10, "alerts@market.example", f"New match: {item}", {
            "kind": "monitor", "trust": "trusted", "entity_key": "market.example:saved-searches",
            "entity_label": "Saved searches", "entity_type": "saved-search",
            "payload": f"New listing: {item}", "event_state": "info",
        })
        for i, item in enumerate([
            "8TB HDD", "Xeon Platinum 8280", "EPYC 7742", "Tesla V100 32G PCIe",
            "ryzen bent pins", "Tesla A100 PCIe", "16G 2666 ECC",
        ])
    ],
    ("pharmacy", 9.0, "deals@pharmacy.example", "BOGO this week", {
        "kind": "promotional", "trust": "trusted",
        "payload": "Buy one get one, and 50% off photos with a code",
    }),
    ("tools", 9.5, "sale@tools.example", "Black Friday extended", {
        "kind": "promotional", "trust": "trusted",
        "payload": "Black Friday extended; coupons expire Sunday",
    }),
    ("balance", 10.0, "alerts@bank.example", "Low balance alert", {
        "kind": "monitor", "trust": "trusted", "needs_you": True, "urgency": "high",
        "entity_key": "bank.example:checking", "entity_label": "Checking",
        "payload": "Checking is below your $100 threshold", "event_state": "firing",
        "reading": {"value": 82.17, "unit": "USD", "delta_pct": None, "window": "",
                    "items": []},
    }),
    ("btc1", 11.0, "alerts@exchange.example", "BTC price alert", {
        "kind": "monitor", "trust": "trusted", "entity_key": "exchange.example:btc",
        "entity_label": "BTC", "payload": "BTC is down 4.79% over 7h", "event_state": "info",
        "reading": {"value": 47000.0, "unit": "USD", "delta_pct": -4.79, "window": "7h",
                    "items": []},
    }),
    ("autopay", 11.5, "offers@card.example", "Set up autopay", {
        "kind": "account", "trust": "trusted", "entity_key": "card.example:credit-card",
        "entity_label": "Credit card", "payload": "Autopay is available for your card",
    }),
    ("device", 12.0, "security@pay.example", "New device added", {
        "kind": "account", "trust": "trusted", "needs_you": True, "urgency": "high",
        "entity_key": "pay.example:account", "entity_label": "Payment account",
        "payload": "A new device was added to your account",
    }),
    ("payment", 12.5, "receipts@pay.example", "You sent $350.00", {
        "kind": "account", "trust": "trusted", "entity_key": "pay.example:account",
        "entity_label": "Payment account", "payload": "You sent a $350.00 payment",
    }),
    ("disk", 13.0, "root@hal.home.example", "SMART error on /dev/sdq", {
        "kind": "monitor", "trust": "trusted", "needs_you": True, "urgency": "critical",
        "entity_key": "hal.home.example:dev-sdq", "entity_label": "hal /dev/sdq",
        "payload": "SMART self-test log read failed on /dev/sdq", "event_state": "firing",
    }),
    ("stars", 14.0, "rewards@coffee.example", "Your stars expire soon", {
        "kind": "account", "trust": "trusted", "entity_key": "coffee.example:rewards",
        "entity_label": "Rewards", "payload": "12 stars expire 01/01", "deadline": "next-jan-1",
    }),
    ("tax", 15.0, "hello@taxes.example", "Confirm your information", {
        "kind": "account", "trust": "trusted", "entity_key": "taxes.example:return",
        "entity_label": "Tax return", "payload": "Confirm your 2026 information",
    }),
    ("btc2", 16.0, "alerts@exchange.example", "BTC price alert", {
        "kind": "monitor", "trust": "trusted", "entity_key": "exchange.example:btc",
        "entity_label": "BTC", "payload": "BTC is down 8.25% over 4h", "event_state": "info",
        "reading": {"value": 45025.91, "unit": "USD", "delta_pct": -8.25, "window": "4h",
                    "items": []},
    }),
    ("giftcards", 17.0, "alex@freemail.example", "Quick favour", {
        # It asks for something, but suspicious mail never goes in Needs you.
        "kind": "conversation", "trust": "suspicious", "needs_you": True,
        "payload": "Suspicious: claims to be from Alex",  # asks aren't kept when suspicious
    }),
    ("lunch", 18.0, "sam@friend.example", "Lunch on Friday?", {
        "kind": "conversation", "trust": "trusted", "payload": "Sam asks about lunch Friday",
        "asks": ["Are you free for lunch on Friday?"],
    }),
]  # fmt: skip
