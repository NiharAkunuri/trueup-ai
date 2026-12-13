"""Seed the demo cases into DB_PATH if empty (cloud startup, DATA_SOURCE=demo).

Opens the AR (Kaveri) and GSTR-2B (Zenith) demo cases so the dashboard shows
populated investigations without any Tally connection. Idempotent: does nothing
if the database already has cases.
"""
import config
import store
import case_service


def main() -> None:
    conn = store.connect(config.DB_PATH)
    try:
        existing = len(store.list_investigations(conn))
    except Exception:
        existing = 0

    if existing == 0:
        for playbook in ("ar", "gstr2b"):
            try:
                case_service.start_demo_case(playbook)
            except Exception as exc:  # noqa: BLE001 - never block startup
                print(f"[seed] {playbook} failed: {exc}")
        existing = len(store.list_investigations(store.connect(config.DB_PATH)))

    print(f"[seed] demo cases ready: {existing} (db={config.DB_PATH})")


if __name__ == "__main__":
    main()
