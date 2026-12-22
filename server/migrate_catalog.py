"""Explicit maintenance command. Never invoked by web startup."""
import argparse
import os

from app import SCHEMA, catalog_backend, connect, writes_frozen


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", required=True, choices=("render", "neon"))
    parser.add_argument("--apply-schema", required=True, action="store_true",
                        help="explicitly authorize catalog DDL and seed in the selected database")
    args = parser.parse_args(argv)
    if not args.apply_schema or os.environ.get("MAP_BACKEND") != args.backend or catalog_backend() != args.backend:
        parser.error("Explicit MAP_BACKEND must match --backend.")
    if writes_frozen():
        parser.error("Use an isolated maintenance environment where writes are explicitly enabled.")
    try:
        with connect() as db:
            db.execute("SET LOCAL lock_timeout = '5s'")
            db.execute("SET LOCAL statement_timeout = '60s'")
            db.execute(SCHEMA)
    except Exception:
        parser.exit(1, "Catalog schema maintenance failed; no database details emitted.\n")
    print("Catalog schema maintenance completed.")


if __name__ == "__main__":
    main()
