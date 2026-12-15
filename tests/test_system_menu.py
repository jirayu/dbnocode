"""Regression tests for the default System menu (backup / restore as CSV).

Two things are guarded:

1. Every project's main menu must expose ``backup_export`` / ``backup_import``
   on a surface the runner actually renders (a layout ``center_menu`` or a
   layout ``top_menus`` pulldown) — never only in the parser's app-level
   ``top_menus``, which nothing reads.
2. The injected labels are the CSV-flavoured "Backup to CSV" /
   "Restore from CSV" pair, registered once each.

Run:  python tests/test_system_menu.py
"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as M                                    # noqa: E402
from dsl_lib import CompactDSLParser                # noqa: E402
from dsl_lib.compact_parser import CompactDSLParser as P  # noqa: E402

BACKUP_ACTIONS = ("backup_export", "backup_import")


def _rendered_actions(layout):
    acts = [i.get("action") for i in (layout.get("center_menu") or [])]
    for pd in (layout.get("top_menus") or []):
        acts.extend(i.get("action") for i in (pd.get("items") or []))
    return [a for a in acts if a]


def _inject(app):
    """Run the injection against a hand-built app dict."""
    p = P.__new__(P)
    p.app = app
    p._inject_system_menu()
    return app


def test_every_project_exposes_backup_on_rendered_surface():
    checked = 0
    for path in sorted(glob.glob("scripts/*.dsl")):
        try:
            app = CompactDSLParser(M._load_dsl_with_includes(path)).parse()
        except Exception:
            continue  # verbose/demo scripts that do not parse as compact
        layout = app["layouts"].get("main_menu")
        assert layout is not None, f"{path}: no main_menu"
        acts = _rendered_actions(layout)
        for action in BACKUP_ACTIONS:
            assert action in acts, f"{path}: {action} missing from rendered menu"
            assert acts.count(action) == 1, f"{path}: {action} listed twice"
        labels = [i.get("label") for i in (layout.get("center_menu") or [])]
        assert "Backup to CSV" in labels, f"{path}: label missing"
        assert "Restore from CSV" in labels, f"{path}: label missing"
        checked += 1
    assert checked >= 4, f"only {checked} projects parsed"
    print(f"ok  {checked} projects expose Backup/Restore on the rendered menu")


def test_backup_items_never_left_in_dead_app_top_menus():
    for path in sorted(glob.glob("scripts/*.dsl")):
        try:
            app = CompactDSLParser(M._load_dsl_with_includes(path)).parse()
        except Exception:
            continue
        layout = app["layouts"].get("main_menu") or {}
        rendered = set(_rendered_actions(layout))
        dead = {i.get("action")
                for g in (app.get("top_menus") or [])
                for i in (g.get("items") or [])}
        only_dead = set(BACKUP_ACTIONS) & dead - rendered
        assert not only_dead, f"{path}: unreachable {sorted(only_dead)}"
    print("ok  no project keeps backup actions in an unrendered top_menus")


def test_center_menu_without_system_actions_gets_section():
    app = _inject({
        "actions": {},
        "layouts": {"main_menu": {"center_menu": [
            {"label": "Items", "action": "goto_items"},
        ]}},
    })
    center = app["layouts"]["main_menu"]["center_menu"]
    labels = [i.get("label") for i in center]
    assert "System" in labels, labels
    assert "Backup to CSV" in labels and "Restore from CSV" in labels
    assert labels.index("System") > labels.index("Items"), labels
    print("ok  center-only app gets a System section with both CSV items")


def test_center_menu_with_system_actions_inserts_after_last():
    app = _inject({
        "actions": {},
        "layouts": {"main_menu": {"center_menu": [
            {"label": "Items", "action": "goto_items"},
            {"label": "Settings", "action": "business_settings"},
            {"label": "Reset", "action": "reset_data"},
            {"label": "Exit", "action": "exit_app"},
        ]}},
    })
    acts = [i.get("action") for i in app["layouts"]["main_menu"]["center_menu"]]
    assert acts[-1] == "exit_app", acts
    assert acts.index("backup_export") > acts.index("reset_data"), acts
    assert acts.index("backup_import") == acts.index("backup_export") + 1, acts
    print("ok  center app inserts CSV items right after the last system action")


def test_existing_system_section_is_reused():
    """Generated projects already declare GROUP "System" (with Exit) — the CSV
    items must land inside that section, not in a second System header."""
    app = _inject({
        "actions": {},
        "layouts": {"main_menu": {"center_menu": [
            {"label": "Master Data", "section": True},
            {"label": "Items", "action": "goto_items"},
            {"label": "System", "section": True},
            {"label": "Exit", "action": "exit_app"},
        ]}},
    })
    center = app["layouts"]["main_menu"]["center_menu"]
    sections = [i.get("label") for i in center if i.get("section")]
    assert sections.count("System") == 1, sections
    acts = [i.get("action") for i in center]
    assert "backup_export" in acts and "backup_import" in acts, acts
    # still inside the System block (Exit is last), no duplicated label
    assert acts.index("backup_export") < acts.index("exit_app"), acts
    print("ok  existing System section is reused for the CSV items")


def test_generated_project_template_end_to_end():
    """The init_app template (GROUP ... => MASTERMENU) must expose both items."""
    dsl = '''
APP "Tiny" VERSION "1.0"
DATASOURCE "tiny_db" ADAPTER "sqlite"
FORM item TITLE "Item"
  item_code | 15 | req
  LIST item_code:15
END
MENU "Tiny"
  GROUP "Master Data"
    "Items" => item
  END
  GROUP "System"
    "Exit" => EXIT
  END
END
'''
    app = CompactDSLParser(dsl).parse()
    center = app["layouts"]["main_menu"]["center_menu"]
    acts = [i.get("action") for i in center]
    assert "backup_export" in acts and "backup_import" in acts, acts
    sections = [i.get("label") for i in center if i.get("section")]
    assert sections.count("System") == 1, sections
    print("ok  generated project template exposes Backup/Restore once")


def test_pulldown_layout_gets_system_group():
    app = _inject({
        "actions": {},
        "layouts": {"main_menu": {
            "top_menus": [{"label": "File",
                           "items": [{"label": "Exit", "action": "exit_app"}]}],
            "center_menu": [],
        }},
    })
    tops = app["layouts"]["main_menu"]["top_menus"]
    sys_pd = [g for g in tops if g.get("label") == "System"]
    assert len(sys_pd) == 1, tops
    acts = [i["action"] for i in sys_pd[0]["items"]]
    assert "backup_export" in acts and "backup_import" in acts, acts
    assert app.get("top_menus") is None, "must not inject into dead app-level list"
    print("ok  pulldown app gets a System group in the layout bar")


def test_app_without_menu_gets_default_system_menu():
    app = _inject({"actions": {}, "layouts": {}})
    layout = app["layouts"]["main_menu"]
    acts = [i.get("action") for i in layout["center_menu"]]
    assert "backup_export" in acts and "backup_import" in acts, acts
    assert "exit_app" in acts, acts
    print("ok  menu-less app gets a default System menu")


if __name__ == "__main__":
    for fn in (test_every_project_exposes_backup_on_rendered_surface,
               test_backup_items_never_left_in_dead_app_top_menus,
               test_center_menu_without_system_actions_gets_section,
               test_center_menu_with_system_actions_inserts_after_last,
               test_existing_system_section_is_reused,
               test_generated_project_template_end_to_end,
               test_pulldown_layout_gets_system_group,
               test_app_without_menu_gets_default_system_menu):
        try:
            fn()
        except Exception as exc:
            print("FAIL", fn.__name__, "->", type(exc).__name__, exc)
            sys.exit(1)
    print("ALL SYSTEM MENU TESTS PASSED")
