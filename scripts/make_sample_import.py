"""Writes a small, valid sample workbook for the Excel import (fake data):
    python scripts/make_sample_import.py /tmp/sample_import.xlsx"""
import sys

from openpyxl import Workbook

DATA = {
    "Items": [["sku", "name", "kind", "uom", "reorder_level", "sale_price"],
              ["STEEL", "Steel rod", "raw", "kg", 50, 0], ["BOLT", "Bolt", "raw", "pcs", 0, 0],
              ["WIDGET", "Widget", "finished", "pcs", 0, 500.5]],
    "Partners": [["kind", "name", "gstin"], ["vendor", "SteelCo", "19ABCDE1234F1Z5"], ["customer", "BuyerCo", None]],
    "Warehouses": [["code", "name"], ["MAIN", "Main godown"]],
    "BOMs": [["finished_sku", "output_qty", "component_sku", "qty"], ["WIDGET", 1, "STEEL", 2], ["WIDGET", 1, "BOLT", 4]],
    "OpeningStock": [["sku", "warehouse_code", "qty", "unit_cost"], ["STEEL", "MAIN", 100, 10], ["BOLT", "MAIN", 400, 0.5]],
}

if __name__ == "__main__":
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in DATA.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    wb.save(sys.argv[1] if len(sys.argv) > 1 else "sample_import.xlsx")
