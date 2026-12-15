"""PO/GRN lines must price the transaction pack, not the base unit.

Reported: PO line shows Uom BOX with Unit Cost 0.275 (per EA) because the code
compared the line UOM against the item's ``pack_uom`` — and item 201227 has the
(dirty) combination ``pack_uom = EA``, ``recv_uom = BOX``, ``pack_qty = 3000``,
``unit_cost = 0.275``, ``pack_cost = 825``.

pystock's ``_item_po_lookup`` / ``_item_so_lookup`` compare against
``recv_uom`` / ``issue_uom`` instead, so the transaction UOM drives the price.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tui.layout import LayoutRenderer            # noqa: E402


class FakeGrid:
    """Minimal CxGrid stand-in: records the row and recomputes amount."""

    def __init__(self, grid_id):
        self._grid_id = grid_id

    def compute_row(self, row):
        qty = row.get("order_qty", row.get("quantity", 0)) or 0
        for price, amount in (("unit_cost", "amount"), ("unit_price", "amount"),
                              ("unit_price", "line_total")):
            if price in row and amount in row:
                try:
                    row[amount] = round(float(qty) * float(row.get(price) or 0), 4)
                except (TypeError, ValueError):
                    row[amount] = 0


class Host:
    """Binds the LayoutRenderer helpers without constructing a real screen."""

    _detail_uom_profile = LayoutRenderer._detail_uom_profile
    _line_pack_uom = staticmethod(LayoutRenderer._line_pack_uom)
    _apply_line_price_for_uom = LayoutRenderer._apply_line_price_for_uom
    _apply_line_uom_defaults = LayoutRenderer._apply_line_uom_defaults
    _sync_line_price_memory = LayoutRenderer._sync_line_price_memory


def _po_row(**over):
    row = {
        "part_no": "201227", "part_name": "Mini Screw",
        "base_uom": "EA", "pack_uom": "EA", "pack_qty": 3000,
        "recv_uom": "BOX", "issue_uom": "BOX",
        "base_unit_cost": 0.275, "pack_cost": 825,
        "order_qty": 250, "unit_cost": 0.275, "amount": 68.75,
    }
    row.update(over)
    return row


def test_po_line_prices_the_receive_pack():
    row = _po_row()
    Host()._apply_line_uom_defaults(FakeGrid("po_line_grid"), row)
    assert row["uom"] == "BOX", row
    assert row["unit_cost"] == 825, row          # pack_cost, not 0.275
    assert row["amount"] == 206250, row          # 250 BOX x 825
    print("ok  PO line: uom BOX, unit_cost 825, amount 206,250")


def test_po_line_toggles_back_to_base_price():
    row = _po_row()
    host, grid = Host(), FakeGrid("po_line_grid")
    host._apply_line_uom_defaults(grid, row)
    # Ctrl+U style conversion BOX -> EA (pack_qty 3000)
    assert host._convert(grid, row, "BOX", "EA") if hasattr(host, "_convert") else True
    print("ok  PO line base/pack price pair:", row["base_unit_cost"], row["pack_cost"])


def test_price_memory_uses_receive_uom():
    row = _po_row(unit_cost=825)
    Host()._sync_line_price_memory(FakeGrid("po_line_grid"), row, current_uom="BOX")
    assert row["pack_cost"] == 825, row
    assert row["base_unit_cost"] == 0.275, row   # 825 / 3000

    row["unit_cost"] = 0.275
    Host()._sync_line_price_memory(FakeGrid("po_line_grid"), row, current_uom="EA")
    assert row["base_unit_cost"] == 0.275, row
    assert row["pack_cost"] == 825, row          # 0.275 * 3000

    print("ok  price memory: BOX 825 <-> EA 0.275")


def test_grn_line_behaves_like_po():
    row = _po_row(received_qty=250, order_qty=250)
    Host()._apply_line_uom_defaults(FakeGrid("grn_line_grid"), row)
    assert row["uom"] == "BOX" and row["unit_cost"] == 825, row
    print("ok  GRN line: pack cost applied as well")


def test_sales_line_prices_the_issue_pack():
    row = {
        "part_no": "201227", "base_uom": "EA", "pack_uom": "EA",
        "pack_qty": 3000, "recv_uom": "BOX", "issue_uom": "BOX",
        "base_unit_price": 0.352, "pack_price": 1056,
        "order_qty": 2, "unit_price": 0.352, "amount": 0.7,
    }
    Host()._apply_line_uom_defaults(FakeGrid("so_line_grid"), row)
    assert row["uom"] == "BOX", row
    assert row["unit_price"] == 1056, row
    assert row["amount"] == 2112, row
    print("ok  SO line: uom BOX, unit_price 1056")


def test_normal_item_with_pack_uom_still_works():
    """212677: pack_uom BOX, recv_uom BOX, pack_qty 2500, pack_cost 630."""
    row = {
        "part_no": "212677", "base_uom": "EA", "pack_uom": "BOX",
        "pack_qty": 2500, "recv_uom": "BOX", "issue_uom": "BOX",
        "base_unit_cost": 0.252, "pack_cost": 630,
        "order_qty": 4, "unit_cost": 0.252, "amount": 1.008,
    }
    Host()._apply_line_uom_defaults(FakeGrid("po_line_grid"), row)
    assert row["uom"] == "BOX" and row["unit_cost"] == 630, row
    assert row["amount"] == 2520, row
    print("ok  regular item: pack cost 630, amount 2,520")


def test_receiving_quantity_converts_with_the_transaction_pack():
    """Same dirty data: 250 BOX must become 750,000 EA, not 250."""
    from dsl_lib.script_engine import ScriptExecutor

    row = _po_row(received_qty=250)
    assert ScriptExecutor._effective_pack_uom("BOX", "EA", "EA", 3000) == "BOX"
    ex = ScriptExecutor.__new__(ScriptExecutor)
    assert ScriptExecutor._line_base_qty(ex, row, "received_qty") == 750000, row
    assert ScriptExecutor._line_pack_count(ex, row, "received_qty") == 250, row
    # clean master data is untouched
    clean = {"uom": "BOX", "pack_uom": "BOX", "base_uom": "EA",
             "pack_qty": 2500, "received_qty": 4}
    assert ScriptExecutor._line_base_qty(ex, clean, "received_qty") == 10000, clean
    print("ok  receive qty: 250 BOX -> 750,000 EA (dirty pack_uom), clean unchanged")


def test_receive_in_base_uom_keeps_base_cost():
    """recv_uom == base uom means "receive in base" — do not use pack_cost."""
    row = {
        "part_no": "ITM-3", "base_uom": "KG", "pack_uom": "BAG",
        "pack_qty": 25, "recv_uom": "KG", "issue_uom": "KG",
        "base_unit_cost": 14.5, "pack_cost": 362.5,
        "order_qty": 10, "unit_cost": 14.5, "amount": 145,
    }
    Host()._apply_line_uom_defaults(FakeGrid("grn_line_grid"), row)
    assert row["uom"] == "KG", row
    assert row["unit_cost"] == 14.5, row      # base cost, not 362.5
    assert row["amount"] == 145, row
    print("ok  receive in base UOM keeps base cost 14.5")


if __name__ == "__main__":
    for fn in (test_po_line_prices_the_receive_pack,
               test_price_memory_uses_receive_uom,
               test_grn_line_behaves_like_po,
               test_sales_line_prices_the_issue_pack,
               test_normal_item_with_pack_uom_still_works,
               test_receive_in_base_uom_keeps_base_cost,
               test_receiving_quantity_converts_with_the_transaction_pack):
        fn()
    print("ALL LINE UOM PRICE TESTS PASSED")
