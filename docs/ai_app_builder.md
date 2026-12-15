# Build a New App with an AI Assistant — Step-by-Step

You do **not** need to write DSL by hand. Describe the application you want,
hand an AI assistant the reference files in this folder, and let it write
`scripts/my_app.dsl` for you. You stay in control: you paste the prompt, you
run the validation command, and you test every screen.

This guide walks through the whole process from an empty folder to a working
application: create the project, prepare the context, write the prompt, build
one screen at a time, validate, run, and test.

---

## What you will end up with

```
my_app/
├── main.py                 DSL engine entry point (do not edit)
├── run.bat                 double-click launcher
├── README.md               project quick reference
├── dsl_lib/                engine (do not edit)
├── tui/                    terminal screens (do not edit)
├── docs/                   reference documentation
└── scripts/
    ├── my_app.dsl          ← your application (all screens, menus, reports)
    └── ...                 sample scripts you can copy from
```

One plain-text `.dsl` file = one complete application: **forms (with header
fields and detail grids), lists, menus, reports, workflows, scripts and stock
operations**. Database tables are created automatically on first run.

---

## Step 1 — Create a fresh project folder

Run the project generator in the folder where you installed dbnocode:

```bash
python init_app.py
```

(Windows: run `dbnocode_init.exe` for the same wizard.)

The wizard asks for three things:

| Field | Meaning | Example |
|---|---|---|
| **Project folder** | where the new project is created (required) | `D:\projects\workshop` |
| **App title** | shown on the main menu and window title | `Workshop Manager` |
| **Company name** | printed on documents / reports | `Siam Workshop Co., Ltd.` |

Press **F2** to generate the project. The generator copies the engine, the
reference docs, the sample scripts, and creates a starter `scripts/my_app.dsl`
with an Item Master form, a Customer form and a menu. `Tab` / `Shift+Tab`
move between fields, `F2` creates the project, `ESC` cancels.

Now open the new folder and check that it runs:

```bash
cd D:\projects\workshop
python main.py scripts/my_app.dsl
```

You should see the starter "Items / Customers" menu. Press `ESC` to exit.

> If you already have a project, skip this step and keep editing its
> `scripts/my_app.dsl` instead.

---

## Step 2 — Give your AI assistant the reference files

The assistant cannot guess the DSL syntax, so the first message must include
the reference files. Attach or paste the contents of:

1. **`docs/dsl_script_guide.md`** — block terminators, allowed field flags,
   common mistakes, a minimal working example. **Start with this one.**
2. `docs/dsl_tutorial.md` — how forms, details, stock, menus and reports fit
   together.
3. `docs/canonical_dsl.md` — the compact DSL reference.
4. `docs/grammar.ebnf` — the formal grammar (useful when a construct is
   unclear).
5. One sample script, for style: `scripts/01_main_menu_compact.dsl` (small),
   `scripts/02_membership_compact.dsl` (master + detail) or
   `scripts/04_inventory_compact.dsl` (full ERP with stock and reports).

Then add the rules below **verbatim** to the same message. They prevent the
most common mistakes.

---

## Step 3 — Describe your application

Write a short brief. You do not need technical words — business words are
better. Use this template:

```text
Business: <what the company does, one or two sentences>
Users: <who enters data, e.g. purchasing staff, warehouse staff>

1. Master data we keep
   - Items: code, name, unit, cost, price, stock on hand
   - Suppliers, Customers, Warehouses
2. Transactions
   - Purchase Order: supplier, date, lines (item, qty, cost), status
   - Goods Receipt: against a PO, lines (item, qty received), status
   - Stock Issue / Transfer: warehouse, lines, status
3. What posting must do
   - Posting a PO adds the quantity to each item's on-order
   - Posting a receipt adds stock on-hand and reduces on-order
   - Void reverses the effect, and is refused when stock was already moving
4. Reports
   - Stock balance by item
   - Purchase history by supplier
```

Keep the first version **small** — two or three master screens and one
transaction with lines is enough to prove the pattern. Add more later.

---

## Step 4 — Send the master prompt

Copy this, fill in the bracketed parts, and send it together with the files
from Step 2 and your brief from Step 3:

```text
You are building a dbnocode DSL application. I will not write code; you write
`scripts/my_app.dsl` in the compact DSL only, one screen at a time.

Before writing anything, read docs/dsl_script_guide.md (especially the block
terminators table), docs/dsl_tutorial.md and docs/canonical_dsl.md.

Hard rules:
- Edit ONLY scripts/my_app.dsl. Never modify Python files or the engine.
- Use only the compact DSL: FORMs with fields and LISTs, DETAILs, MENUs,
  REPORTs, WORKFLOWs, SCRIPTs, STOCK operations.
- Block terminators are exact: FORM ... END, DETAIL ... END DETAIL,
  SCRIPT ... ENDSCRIPT, WORKFLOW ON status ... END WORKFLOW,
  IF ... END, FOREACH ... END, MENU ... END, GROUP ... END.
- Field flags are limited to: req, num, date, ro, upper, prefix, span, rows,
  default, opts, lookup, fill, filter, formula, num, hidden, CASCADE.
- No quotes around default:, prefix: or opts: values.
- Lookups take a form name only (lookup:item), fills take a field id only.
- Use the existing starter form `item` and `customer` as style reference.

After each change, tell me the exact command to validate:
    python main.py --validate-only scripts/my_app.dsl
and wait for me to paste back the result before continuing.

My application:
<the brief from Step 3>
```

Wait for the answer. The assistant should produce the first version of
`scripts/my_app.dsl`. Save it, then run:

```bash
python main.py --validate-only scripts/my_app.dsl
```

If it says `Semantic validation passed`, run the app:

```bash
python main.py scripts/my_app.dsl
```

---

## Step 5 — Build one screen at a time

Do **not** ask for the whole application in one go. Long answers hide syntax
mistakes and are hard to check. Work in this order:

1. **Master data forms** — item, customer, vendor, warehouse.
2. **Menu** — put the forms under a `GROUP "Master Data"` (the starter
   already does this).
3. **Transaction header + detail** — e.g. Purchase Order with a
   `DETAIL "Order Lines" AS po_line` block, plus a `LIST`.
4. **Status + workflow + scripts** — `status | | ro default:Draft`,
   `WORKFLOW ON status`, `SCRIPT post`, `SCRIPT void`.
5. **Stock movement** — `STOCK RECEIVE` / `STOCK ISSUE` / `STOCK ALLOCATE`
   / `STOCK TRANSFER` inside the scripts.
6. **Reports** — `REPORT ... END REPORT`.
7. **RESET block** — what data to clear and which master fields to zero.

For each step, use a prompt like:

```text
Add a "Purchase Order" form to scripts/my_app.dsl.

Header:
  po_number (prefix PO, req), po_date (date), vendor_code (lookup vendor),
  vendor_name (fill from vendor), status (ro, default Draft), remarks
Lines (detail po_line):
  part_no (lookup item, fill part_name and uom), part_name (ro),
  order_qty (num), uom (ro), unit_cost (num), amount (formula order_qty*unit_cost)
Also add a LIST for Purchase Orders and a menu item under Purchasing.

Validation must pass. Do not change the existing item/customer forms.
```

After it answers: save, validate, then open the screen and test it (add a
line, save, reopen). Then ask for the next piece:

```text
Add a status workflow to the po form: Draft > Posted : post, Posted > Void : void.
The post script must add each line's quantity to the item's on_order
(BASEQTY with the line uom/pack), and void must subtract it again.
Keep the existing forms unchanged.
```

Then, for goods receipt:

```text
Add a Goods Receipt form (header: grn_no, grn_date, po_number lookup po,
warehouse lookup warehouse, status) with lines (part_no, received_qty, unit_cost,
lot_no, uom, pack_uom, pack_qty). Posting uses STOCK RECEIVE per line, adds
on_hand and creates a lot; if po_number is set, reduce the PO line's
received_qty and the item's on_order. Void reverses it.
```

Repeat: **save → validate → run → test → next prompt**.

---

## Step 6 — Read validation messages and fix them

Validation is fast and safe (it does not touch the database). Run it after
every change:

```bash
python main.py --validate-only scripts/my_app.dsl
```

Typical messages and what to change:

| Message contains | Fix |
|---|---|
| `END FORM` / `END SCRIPT` / `END IF` | use `END`, `ENDSCRIPT`, `END` (the terminator table in `docs/dsl_script_guide.md`) |
| `unknown flag: required` | use `req` (and `ro` for read-only) |
| `unknown flag: readonly` | use `ro` |
| `lookup expects a form name` | `lookup:item`, not `lookup:item.part_no` |
| `fill expects a field id` | `fill:part_name`, not `fill:item.part_name` |
| `default value must not be quoted` | `default:Draft`, not `default:"Draft"` |
| `opts must be comma separated` | `opts:PCS,KG,LTR`, no quotes |
| `unknown block` / `unexpected token` | check the table of terminators; delete any `{ }`, `TYPE`, `INDEX`, `FOREIGN KEY` |
| `unknown screen in menu` | the `=> target` in the MENU must match a `FORM` name |

You can paste the exact message back to the assistant:

```text
Validation failed with:
<paste the message and the line number>
Please fix scripts/my_app.dsl without changing unrelated forms.
```

Always paste the **whole** error output, and the surrounding 10 lines of the
script if the message points to a line.

---

## Step 7 — Worked example: from starter to a working app

Starting from the generated project, here is a realistic sequence of prompts
(use them as a template for your own app).

**Round 1 — vendor form**

```text
Add a Vendor form: vendor_code (req, prefix VEN), vendor_name (req),
phone, email, address (span:2), and a LIST. Add it to the menu
under Master Data. Keep the existing forms.
```

**Round 2 — purchase order with lines**

```text
Add a Purchase Order form and its lines as described in my brief
(po form + DETAIL po_line + LIST). Use lookup:item and fill part_name, uom.
Add SUM totals for the line amount if the detail block supports TOTALS.
Add the menu item under Purchasing.
```

**Round 3 — posting**

```text
Add status and workflows to the PO form:
  Draft > Posted : post
  Posted > Void : void
post: for each line add BASEQTY(line.order_qty, line.uom, line.pack_uom,
line.pack_qty) to item.on_order.
void: subtract it again, but FAIL if any line has received_qty > 0.
```

**Round 4 — goods receipt**

```text
Add a Goods Receipt form (grn_no prefix GRN, grn_date, po_number lookup po,
warehouse lookup warehouse, status, remarks) with lines (part_no lookup item,
received_qty, uom, pack_uom, pack_qty, unit_cost, lot_no).
Post: STOCK RECEIVE per line (DATE grn_date, DOC grn_no, WAREHOUSE warehouse,
COST unit_cost, LOT lot_no); if po_number is set, also reduce item.on_order
and increase the matching po_line.received_qty.
Void: reverse the receipt and the PO update.
```

**Round 5 — issue / transfer**

```text
Add a Stock Issue form: issue_no, issue_date, warehouse, status, lines with
issue_qty; post uses STOCK ISSUE per line (warehouse, uom, pack fields),
void reverses. Add a Stock Transfer form with from_wh and to_wh and
STOCK TRANSFER per line.
```

**Round 6 — reports**

```text
Add a Stock Balance report grouped by part_no: item code, name, warehouse
(from warehouse_storage), on_hand, available. Add a Purchase History report
grouped by vendor from po and po_line. Add both to a Reports menu group.
```

**Round 7 — reset**

```text
Add a RESET block: CLEAR the transaction tables (po, po_line, grn, grn_line,
issue, issue_line, transfer, transfer_line, item_lot, item_card,
warehouse_storage, ...); KEEP master tables (item, vendor, customer,
warehouse, business_settings); UPDATE item SET on_hand=0, on_order=0,
allocated=0, back_order=0, available=0.
```

After each round: **save the file**, validate, run, and test the screen.
If a round breaks something that used to work, ask for the fix with the
validation message, not with a new feature.

---

## Step 8 — Test checklist before using the app for real data

Open every screen and check:

- [ ] Menu opens, every item runs, `ESC` returns.
- [ ] A list shows rows; `Enter` edits; `F3` new; `F10` saves; `ESC` cancels.
- [ ] Every `lookup` screen (`F4`) opens and contains the expected records.
- [ ] A detail grid saves lines, reopens with the same lines, and totals
      show the correct sum.
- [ ] `F5` shows the workflow statuses; a post changes the status; a void
      changes it back.
- [ ] Stock numbers: create a PO → `on_order` increases; post a GRN →
      `on_hand` increases and `on_order` decreases; issue/transfer →
      `on_hand` and the warehouse row change; void reverses.
- [ ] Invalid input is refused with a message (required fields, missing
      item, over-issue, void after receipt).
- [ ] Reports show the same numbers as the lists.
- [ ] Reset All Data empties transaction tables and zeroes the master stock
      fields, without deleting master records.
- [ ] System → Backup to CSV / Restore from CSV round-trips the data.

Do this on a **copy** of the project (or an empty database) first.

---

## Step 9 — Keep it maintainable

- Keep the project in git; commit after each working screen.
- For larger apps, split into `scripts/modules/*.dsl` and include them from
  `scripts/main.dsl` with `INCLUDE "modules/03_warehouse.dsl"` (see
  `scripts/main.dsl` in the samples for the pattern).
- Keep the brief in a text file (`docs/app_brief.txt`) and update it when
  requirements change; paste it again for new prompts.
- When the assistant proposes a new keyword or block, ask it to point to the
  reference file that documents it. If it cannot, do not use it.
- Back up the CSV from System → Backup to CSV before trying big refactors.
- Test the same transaction twice (post, void, post) and check the numbers
  match the first run.

---

## Prompt library

**Fix a validation error**

```text
Validation failed with:
<paste the message>
Fix only that error in scripts/my_app.dsl. Do not change other forms.
```

**Add a field to an existing form**

```text
Add a "lead_days" numeric field to the item form, after "unit_price".
Keep the LIST widths tidy and keep the existing fields unchanged.
```

**Add a report**

```text
Add a product report listing part_no, part_name, on_hand from item,
grouped by category, with totals. Add it to the Reports group.
```

**Ask for explanation**

```text
Explain what the SCRIPT post in the po form does, line by line, so I can
verify the stock math before I test it.
```

**Split into modules**

```text
Move the purchasing forms (vendor, po, po_line, grn, grn_line) into
scripts/modules/purchasing.dsl, add INCLUDE from scripts/main.dsl, and make
sure validation still passes.
```

---

## Quick reference (the rules that matter most)

- `FORM` ends with `END`; `SCRIPT` with `ENDSCRIPT`; `IF`/`FOREACH` with `END`;
  `WORKFLOW ON status` with `END WORKFLOW`.
- Field flags: `req`, `num`, `date`, `ro`, `upper`, `prefix:`, `span:`,
  `rows:`, `default:`, `opts:`, `lookup:`, `fill:`, `filter:`, `formula:`,
  `hidden`, `CASCADE`.
- No quotes for `default:`, `prefix:`, `opts:`.
- `lookup:` takes a **form name**; `fill:` takes a **field id**.
- One `.dsl` file can hold forms, menus, reports and scripts. Tables are
  created automatically.
- Validate after every change: `python main.py --validate-only scripts/my_app.dsl`.
- Never modify `main.py`, `dsl_lib/` or `tui/`.

For the complete grammar see `docs/grammar.ebnf`, and for details of every
block see `docs/canonical_dsl.md`, `docs/dsl_tutorial.md` and
`docs/dsl_script_guide.md`.
