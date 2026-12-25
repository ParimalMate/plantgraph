"""What an engineer sees: one piece of equipment, with data from three systems."""

import os

import httpx


def main() -> None:
    base = os.environ.get("API_URL", "http://127.0.0.1:8000")
    with httpx.Client(base_url=base, timeout=30) as http:

        def get(path: str, **params) -> dict:
            response = http.get(path, params=params)
            response.raise_for_status()
            return response.json()

        assert get("/health") == {"status": "ok"}
        summary = get("/quality/summary")
        print("GET /quality/summary")
        print(f"  readings loaded: {summary['datapoints_loaded']:,}")
        for name in ("quarantined_rows", "open_incidents"):
            counts = ", ".join(f"{c['check_name']} {c['count']:,}" for c in summary[name])
            print(f"  {name.replace('_', ' ')}: {counts}")
        print(f"  tags linked: {summary['tags_linked']}, in review: {summary['tags_in_review']}")

        # Find an instrument that all three systems know.
        instruments = [
            item["asset_id"]
            for item in get("/assets/SITE-1/subtree", limit=1000)["items"]
            if item["level"] == "instrument"
        ]
        for asset_id in instruments:
            context = get(f"/assets/{asset_id}/context", limit=3)
            if context["sensors"] and context["alarms"] and context["work_orders"]:
                break
        else:
            raise SystemExit("No instrument is linked to all three systems")

        print(f"\nGET /assets/{asset_id}/context")
        print(f"  {context['asset']['description']}")
        for name, text in (
            ("sensors", lambda r: f"latest value {r['latest_value']:.2f} {r['unit']}"),
            ("alarms", lambda r: f"{r['ts'][:16]} {r['severity']}: {r['message']}"),
            ("work_orders", lambda r: f"{r['order_id']} {r['status']}: {r['description']}"),
        ):
            for row in context[name][:2]:
                print(f"  {name:<12} written as {row['source_tag']!r:<20} {text(row)}")

        sensor = context["sensors"][0]
        day = get(
            f"/timeseries/{sensor['timeseries_id']}/datapoints",
            start="2026-11-01T00:00:00Z",
            end="2026-11-02T00:00:00Z",
            granularity="1h",
        )
        values = ", ".join(f"{item['value']:.1f}" for item in day["items"][:8])
        print(f"\nGET /timeseries/{sensor['timeseries_id']}/datapoints (hourly average)")
        print(f"  {values}, ... {day['unit']}")

        found = get("/search", q=asset_id.lower().replace("-", " "))["items"]
        print(f"\nGET /search?q={asset_id.lower().replace('-', ' ')}")
        for item in found[:3]:
            print(f"  {item['kind']}: {item['title']}")


if __name__ == "__main__":
    main()
