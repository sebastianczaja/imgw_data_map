import argparse
import concurrent.futures
from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import time
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
from hourly_utc import build_repeated_hour_utc_readings, merge_utc_readings, repeated_hour_slots


LOCAL_TZ = ZoneInfo("Europe/Warsaw")
HOURS_INTERVAL = 1009
SUPPORTED_HOURS_INTERVALS = (25, 73, 169, 337, HOURS_INTERVAL)
DEFAULT_WINDOW_DAYS = 42
MAX_WORKERS = 10
TEMPERATURE_URL_BASE = "https://hydro-back.imgw.pl/station/meteo/data?id="


def precipitation_date(timestamp):
    return (
        timestamp.astimezone(timezone.utc) - timedelta(hours=6, microseconds=1)
    ).date().isoformat()

def synoptic_date(timestamp):
    utc_timestamp = timestamp.astimezone(timezone.utc)
    return (
        (utc_timestamp - timedelta(hours=18, microseconds=1)).date()
        + timedelta(days=1)
    ).isoformat()


def select_history_interval(first_date, now):
    first_utc = datetime(first_date.year, first_date.month, first_date.day, tzinfo=timezone.utc)
    required = math.ceil((now - first_utc).total_seconds() / 3600) + 24
    return next((hours for hours in SUPPORTED_HOURS_INTERVALS if hours >= required), None)


def fetch_station_history(station_id, target_dates, utc_dates=(), hours_interval=HOURS_INTERVAL):
    url = (
        f"{TEMPERATURE_URL_BASE}{quote(station_id, safe='')}"
        f"&hoursInterval={hours_interval}"
    )
    last_error = None

    for attempt in range(3):
        try:
            request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urlopen(request, timeout=45) as response:
                payload = json.load(response)

            if not isinstance(payload, dict):
                raise ValueError("API response is not a JSON object")

            readings = {}
            daily_precip = {}
            for source_key, parameter_key in (
                ("temperature", "Ta"),
                ("precip", "Precip"),
            ):
                rows = payload.get(source_key)
                if rows is None:
                    continue
                if not isinstance(rows, list):
                    raise ValueError(f"API field {source_key} is not a list")

                for row in rows:
                    if not isinstance(row, dict) or row.get("date") is None:
                        continue
                    if row.get("value") is None:
                        continue

                    timestamp = datetime.fromisoformat(
                        row["date"].replace("Z", "+00:00")
                    )
                    if timestamp.tzinfo is None:
                        raise ValueError("API returned a timezone-naive timestamp")
                    if timestamp.minute or timestamp.second or timestamp.microsecond:
                        continue

                    local_timestamp = timestamp.astimezone(LOCAL_TZ)
                    date_key = local_timestamp.date().isoformat()
                    daily_date = (
                        synoptic_date(timestamp)
                        if parameter_key == "Ta"
                        else precipitation_date(timestamp)
                    )
                    if date_key not in target_dates and daily_date not in target_dates:
                        continue

                    value = float(row["value"])
                    if not math.isfinite(value):
                        continue

                    if date_key in target_dates:
                        hour_key = f"{local_timestamp.hour:02d}"
                        readings.setdefault(date_key, {}).setdefault(hour_key, {})[
                            parameter_key
                        ] = value
                    utc_timestamp = timestamp.astimezone(timezone.utc)
                    if (parameter_key == "Precip" and daily_date in target_dates
                            and utc_timestamp.minute == 0 and utc_timestamp.second == 0
                            and utc_timestamp.microsecond == 0):
                        daily_precip.setdefault(daily_date, {})[utc_timestamp] = value

            wind = payload.get("wind")
            wind_points = {}
            if isinstance(wind, dict):
                for source_key in ("velocityObs", "velocityTel", "maxVelocity"):
                    points = []
                    for row in wind.get(source_key) or []:
                        if not isinstance(row, dict) or row.get("date") is None:
                            continue
                        if row.get("value") is None:
                            continue

                        timestamp = datetime.fromisoformat(
                            row["date"].replace("Z", "+00:00")
                        )
                        if timestamp.tzinfo is None:
                            raise ValueError("API returned a timezone-naive timestamp")
                        local_timestamp = timestamp.astimezone(LOCAL_TZ)
                        date_key = local_timestamp.date().isoformat()
                        daily_date = synoptic_date(timestamp)
                        utc_timestamp = timestamp.astimezone(timezone.utc)
                        is_synoptic_boundary = (
                            utc_timestamp.hour == 18
                            and utc_timestamp.minute == 0
                            and utc_timestamp.second == 0
                            and utc_timestamp.microsecond == 0
                        )
                        next_synoptic_date = (
                            (utc_timestamp.date() + timedelta(days=1)).isoformat()
                            if is_synoptic_boundary
                            else None
                        )
                        if (
                            date_key not in target_dates
                            and daily_date not in target_dates
                            and next_synoptic_date not in target_dates
                        ):
                            continue

                        value = float(row["value"])
                        if math.isfinite(value):
                            points.append((local_timestamp, value))
                    wind_points[source_key] = points

                hourly_wind = {}
                for timestamp, value in wind_points["velocityObs"]:
                    if timestamp.minute == 0:
                        key = (timestamp.date().isoformat(), timestamp.hour)
                        hourly_wind.setdefault(key, {})["Wind_avg"] = value

                telemetry_by_hour = {}
                for timestamp, value in wind_points["velocityTel"]:
                    key = (timestamp.date().isoformat(), timestamp.hour)
                    telemetry_by_hour.setdefault(key, []).append(value)

                for key, values in telemetry_by_hour.items():
                    hourly_wind.setdefault(key, {}).setdefault(
                        "Wind_avg", round(sum(values) / len(values), 1)
                    )

                gusts_by_hour = {}
                for timestamp, value in wind_points["maxVelocity"]:
                    hour = timestamp.hour + (1 if timestamp.minute else 0)
                    date_key = timestamp.date().isoformat()
                    if hour == 24:
                        next_date = timestamp.date() + timedelta(days=1)
                        date_key = next_date.isoformat()
                        hour = 0
                    if date_key in target_dates:
                        key = (date_key, hour)
                        gusts_by_hour.setdefault(key, []).append(value)

                for key, values in gusts_by_hour.items():
                    hourly_wind.setdefault(key, {})["Wind_max"] = max(values)

                for (date_key, hour), parameters in hourly_wind.items():
                    if date_key not in target_dates:
                        continue
                    readings.setdefault(date_key, {}).setdefault(
                        f"{hour:02d}", {}
                    ).update(parameters)

            daily_readings = {}
            wind_by_date = {}
            for source_key, points in wind_points.items():
                for timestamp, value in points:
                    utc_timestamp = timestamp.astimezone(timezone.utc)
                    daily_date = synoptic_date(timestamp)
                    if daily_date in target_dates:
                        wind_by_date.setdefault(daily_date, {}).setdefault(
                            source_key, []
                        ).append(value)
                    if (
                        utc_timestamp.hour == 18
                        and utc_timestamp.minute == 0
                        and utc_timestamp.second == 0
                        and utc_timestamp.microsecond == 0
                    ):
                        boundary_date = (
                            utc_timestamp.date() + timedelta(days=1)
                        ).isoformat()
                        if boundary_date in target_dates:
                            wind_by_date.setdefault(boundary_date, {}).setdefault(
                                source_key, []
                            ).append(value)

            for date_key in target_dates:
                daily = {}
                precip_values = daily_precip.get(date_key, {})
                if precip_values:
                    daily["Number_of_precip_measurements"] = len(precip_values)
                    if len(precip_values) == 24:
                        daily["Precip_24h"] = sum(precip_values.values())

                wind_values = wind_by_date.get(date_key, {})
                speeds = wind_values.get("velocityTel") or wind_values.get(
                    "velocityObs"
                )
                gusts = wind_values.get("maxVelocity", [])
                if speeds:
                    daily["Wind_avg"] = round(sum(speeds) / len(speeds), 1)
                if gusts:
                    daily["Wind_max"] = max(gusts)
                if daily:
                    daily_readings[date_key] = daily

            for date_key in utc_dates:
                for hour, utc_readings in build_repeated_hour_utc_readings(payload, date.fromisoformat(date_key)).items():
                    readings.setdefault(date_key, {}).setdefault(hour, {})["UTC"] = utc_readings

            return station_id, readings, daily_readings, None
        except (OSError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as error:
            last_error = error
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))

    return station_id, {}, {}, f"{type(last_error).__name__}: {last_error}"


def add_missing_readings(document, station_readings, counts):
    for feature in document.get("features", []):
        properties = feature.get("properties", {})
        if properties.get("Status") != "ACTIVE":
            continue

        hourly = properties.get("Hourly")
        hourly_readings = station_readings.get(str(properties.get("Station_id")), {})
        if not isinstance(hourly, dict):
            continue

        if properties.get("Activity_check_failed") and any(
            isinstance(values, dict) and any(
                values.get(key) is not None for key in ("Ta", "Precip", "Wind_avg", "Wind_max")
            )
            for values in hourly_readings.values()
        ):
            del properties["Activity_check_failed"]
            counts["Activity_check_failed"] = counts.get("Activity_check_failed", 0) + 1

        for hour_key, parameters in hourly_readings.items():
            hour = hourly.get(hour_key)
            if not isinstance(hour, dict):
                continue

            for parameter_key, value in parameters.items():
                if parameter_key == "UTC":
                    additions = merge_utc_readings(hour, value)
                    if additions:
                        counts.setdefault(hour_key, {}).setdefault(parameter_key, 0)
                        counts[hour_key][parameter_key] += additions
                    continue
                if hour.get(parameter_key) is None or hour.get(parameter_key) == "":
                    hour[parameter_key] = value
                    counts.setdefault(hour_key, {}).setdefault(parameter_key, 0)
                    counts[hour_key][parameter_key] += 1


def refresh_daily_readings(document, station_readings, counts, refreshed_station_ids=None):
    for feature in document.get("features", []):
        properties = feature.get("properties", {})
        if properties.get("Status") != "ACTIVE":
            continue

        station_id = str(properties.get("Station_id"))
        station_values = station_readings.get(station_id, {})
        keep_complete_precipitation = (
            "Precip_24h" not in station_values
            and properties.get("Number_of_precip_measurements") == 24
            and properties.get("Precip_24h") is not None
        )
        if refreshed_station_ids and station_id in refreshed_station_ids:
            for parameter_key in ("Precip_24h", "Number_of_precip_measurements"):
                if keep_complete_precipitation:
                    continue
                if parameter_key not in station_values and parameter_key in properties:
                    del properties[parameter_key]
                    counts[parameter_key] = counts.get(parameter_key, 0) + 1
        for parameter_key, value in station_values.items():
            if keep_complete_precipitation and parameter_key == "Number_of_precip_measurements":
                continue
            if properties.get(parameter_key) != value:
                properties[parameter_key] = value
                counts[parameter_key] = counts.get(parameter_key, 0) + 1


def select_hourly_readings(readings, date_key, utc_only):
    hourly = readings.get(date_key, {})
    if not utc_only:
        return hourly
    return {hour: {"UTC": values["UTC"]} for hour, values in hourly.items() if "UTC" in values}


def has_hourly_observations(properties):
    hourly = properties.get("Hourly")
    return isinstance(hourly, dict) and any(
        isinstance(values, dict)
        and any(values.get(key) is not None for key in ("Ta", "Precip", "Wind_avg", "Wind_max"))
        for values in hourly.values()
    )


def initialize_hourly(document):
    changed = False
    for feature in document.get("features", []):
        properties = feature.get("properties", {})
        if properties.get("Status") != "ACTIVE":
            continue

        hourly = properties.get("Hourly")
        if not isinstance(hourly, dict):
            hourly = {}
            properties["Hourly"] = hourly
            changed = True

        for hour in range(24):
            hour_key = f"{hour:02d}"
            if not isinstance(hourly.get(hour_key), dict):
                hourly[hour_key] = {}
                changed = True

    return changed


def main():
    parser = argparse.ArgumentParser(
        description="Backfill missing hourly data from IMGW station history."
    )
    parser.add_argument(
        "--from-date",
        type=date.fromisoformat,
        help="First date to backfill (YYYY-MM-DD); defaults to the recent window.",
    )
    parser.add_argument(
        "--to-date",
        type=date.fromisoformat,
        help="Last date to backfill (YYYY-MM-DD); defaults to today.",
    )
    parser.add_argument(
        "--utc-only",
        action="store_true",
        help="Recover only the two UTC readings for repeated local hours.",
    )
    args = parser.parse_args()

    root = Path(__file__).resolve().parent
    data_dir = root / "imgw_data"
    dates_path = data_dir / "dates.json"
    with dates_path.open(encoding="utf-8") as dates_file:
        available_dates = json.load(dates_file)
    if not isinstance(available_dates, list):
        raise ValueError(f"{dates_path} must contain a JSON array")

    today = datetime.now(LOCAL_TZ).date()
    start_date = args.from_date or today - timedelta(days=DEFAULT_WINDOW_DAYS - 1)
    end_date = args.to_date or today
    if start_date > end_date:
        raise ValueError("--from-date must not be later than --to-date")
    if end_date > today:
        raise ValueError("--to-date must not be in the future")

    target_dates = set()
    documents = {}
    missing_files = []

    for date_value in available_dates:
        if not isinstance(date_value, str):
            continue
        try:
            file_date = date.fromisoformat(date_value)
        except ValueError:
            continue
        if not start_date <= file_date <= end_date:
            continue

        file_path = data_dir / f"{date_value}.geojson"
        if not file_path.is_file():
            missing_files.append(date_value)
            continue
        with file_path.open(encoding="utf-8") as data_file:
            documents[date_value] = json.load(data_file)
        target_dates.add(date_value)

    if not target_dates:
        raise RuntimeError(
            f"No dated GeoJSON files found between {start_date} and {end_date}"
        )

    utc_dates = tuple(date_key for date_key in target_dates if repeated_hour_slots(date.fromisoformat(date_key)))
    if args.utc_only and not utc_dates:
        raise ValueError("Selected dates do not include a repeated local hour")

    structure_changed_dates = set() if args.utc_only else {
        date_key
        for date_key, document in documents.items()
        if initialize_hourly(document)
    }

    station_ids = sorted(
        {
            str(feature["properties"]["Station_id"])
            for document in documents.values()
            for feature in document.get("features", [])
            if feature.get("properties", {}).get("Status") == "ACTIVE"
            and feature.get("properties", {}).get("Station_id") is not None
            and (
                not args.utc_only
                or has_hourly_observations(feature["properties"])
            )
        }
    )
    if not station_ids:
        raise RuntimeError("No active station IDs found in recent GeoJSON files")

    readings_by_station = {}
    daily_readings_by_station = {}
    failures = []
    interval_dates = utc_dates if args.utc_only else target_dates
    first_date = min(date.fromisoformat(date_key) for date_key in interval_dates)
    hours_interval = select_history_interval(first_date, datetime.now(timezone.utc))
    if hours_interval is None:
        if args.utc_only:
            raise ValueError(f"Requested UTC history exceeds the configured {HOURS_INTERVAL}-hour window")
        hours_interval = HOURS_INTERVAL
        print(f"Requested range exceeds {HOURS_INTERVAL} hours; older observations may be unavailable.")
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(fetch_station_history, station_id, target_dates, utc_dates, hours_interval): station_id
            for station_id in station_ids
        }
        for future in concurrent.futures.as_completed(futures):
            station_id, readings, daily_readings, error = future.result()
            if error:
                failures.append((station_id, error))
            else:
                readings_by_station[station_id] = readings
                daily_readings_by_station[station_id] = daily_readings

    if not readings_by_station:
        raise RuntimeError(
            f"No station history could be fetched; first errors: {failures[:10]}"
        )

    latest_document = None
    latest_path = root / "imgw_data.geojson"
    today_key = today.isoformat()
    if today_key in documents and latest_path.is_file():
        with latest_path.open(encoding="utf-8") as latest_file:
            latest_document = json.load(latest_file)
        if not args.utc_only and initialize_hourly(latest_document):
            structure_changed_dates.add(today_key)

    additions_by_date = {date_key: {} for date_key in target_dates}
    documents_to_write = dict(documents)
    for date_key, document in documents.items():
        date_readings = {
            station_id: select_hourly_readings(readings, date_key, args.utc_only)
            for station_id, readings in readings_by_station.items()
            if date_key in readings
        }
        add_missing_readings(
            document,
            date_readings,
            additions_by_date[date_key],
        )
        date_daily_readings = {
            station_id: readings[date_key]
            for station_id, readings in daily_readings_by_station.items()
            if date_key in readings
        }
        if not args.utc_only:
            refresh_daily_readings(
                document,
                date_daily_readings,
                additions_by_date[date_key],
                set(daily_readings_by_station),
            )

    if latest_document is not None:
        add_missing_readings(
            latest_document,
            {
                station_id: select_hourly_readings(readings, today_key, args.utc_only)
                for station_id, readings in readings_by_station.items()
                if today_key in readings
            },
            additions_by_date[today_key],
        )
        if not args.utc_only:
            refresh_daily_readings(
                latest_document,
                {
                    station_id: readings[today_key]
                    for station_id, readings in daily_readings_by_station.items()
                    if today_key in readings
                },
                additions_by_date[today_key],
                set(daily_readings_by_station),
            )

    changed_dates = [
        date_key
        for date_key, counts in additions_by_date.items()
        if date_key in structure_changed_dates
        or any(counts_by_parameter for counts_by_parameter in counts.values())
    ]
    if not changed_dates:
        print("Recent GeoJSON files already contain all available IMGW readings.")
    else:
        temporary_files = []
        try:
            for date_key in changed_dates:
                file_path = data_dir / f"{date_key}.geojson"
                temporary_path = file_path.with_name(file_path.name + ".backfill-tmp")
                temporary_path.write_text(
                    json.dumps(documents_to_write[date_key], ensure_ascii=False, indent=4),
                    encoding="utf-8",
                )
                with temporary_path.open(encoding="utf-8") as temporary_file:
                    json.load(temporary_file)
                temporary_files.append((temporary_path, file_path))

            if latest_document is not None and today_key in changed_dates:
                temporary_path = latest_path.with_name(latest_path.name + ".backfill-tmp")
                temporary_path.write_text(
                    json.dumps(latest_document, ensure_ascii=False, indent=4),
                    encoding="utf-8",
                )
                with temporary_path.open(encoding="utf-8") as temporary_file:
                    json.load(temporary_file)
                temporary_files.append((temporary_path, latest_path))

            for temporary_path, file_path in temporary_files:
                os.replace(temporary_path, file_path)
        finally:
            for temporary_path, _ in temporary_files:
                if temporary_path.exists():
                    temporary_path.unlink()

        for date_key in changed_dates:
            print(f"{date_key}: {json.dumps(additions_by_date[date_key], sort_keys=True)}")

    print(
        f"IMGW history checked: {len(station_ids)} stations, "
        f"{len(readings_by_station)} successful responses, "
        f"{len(target_dates)} daily files."
    )
    if missing_files:
        print(f"Missing dated files skipped: {', '.join(missing_files)}")
    if failures:
        print(
            f"History unavailable for {len(failures)} stations; "
            f"first failures: {failures[:20]}"
        )


if __name__ == "__main__":
    main()
