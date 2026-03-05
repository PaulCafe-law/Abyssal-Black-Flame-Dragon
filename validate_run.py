import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path


SCHEMA_PATH = Path(__file__).resolve().parent / "schema_v0.json"


def print_status(level, message):
    print(f"[{level}] {message}")


def load_schema():
    with SCHEMA_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def check_file_presence(run_dir, schema, errors, warnings):
    available = {}

    for name in schema["required_files"]:
        path = run_dir / name
        if not path.is_file():
            errors.append(f"required file missing: {name}")
            print_status("FAIL", f"{name}: file is missing")
            available[name] = False
            continue
        if path.stat().st_size == 0:
            errors.append(f"required file is empty: {name}")
            print_status("FAIL", f"{name}: file size is 0 bytes")
            available[name] = False
            continue
        print_status("OK", f"{name}: exists and is non-empty")
        available[name] = True

    for name in schema["optional_files"]:
        path = run_dir / name
        if not path.is_file():
            warnings.append(f"optional file missing: {name}")
            print_status("WARN", f"{name}: optional file is missing")
            available[name] = False
            continue
        if path.stat().st_size == 0:
            warnings.append(f"optional file is empty: {name}")
            print_status("WARN", f"{name}: optional file is 0 bytes")
            available[name] = False
            continue
        print_status("OK", f"{name}: optional file exists and is non-empty")
        available[name] = True

    return available


def validate_csv(csv_path, required_columns, min_rows, timestamp_rule, label):
    errors = []
    result = {
        "row_count": 0,
        "min_ts": None,
        "max_ts": None,
        "timestamps_valid": False,
    }

    try:
        with csv_path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            try:
                header = next(reader)
            except StopIteration:
                errors.append(f"{label}: file has no header row")
                print_status("FAIL", f"{label}: file has no header row")
                return result, errors

            missing_columns = [column for column in required_columns if column not in header]
            if missing_columns:
                errors.append(f"{label}: missing columns: {', '.join(missing_columns)}")
                print_status("FAIL", f"{label}: missing columns: {', '.join(missing_columns)}")
            else:
                print_status("OK", f"{label}: required columns are present")

            if "t_ns" not in header:
                errors.append(f"{label}: missing required t_ns column")
                print_status("FAIL", f"{label}: missing t_ns column, cannot validate timestamps")
                return result, errors

            t_ns_index = header.index("t_ns")
            previous_t_ns = None
            timestamps_valid = True
            first_order_violation_reported = False
            first_parse_failure_reported = False

            for row_index, row in enumerate(reader, start=1):
                result["row_count"] += 1
                raw_value = row[t_ns_index].strip() if t_ns_index < len(row) else ""
                try:
                    current_t_ns = int(raw_value)
                except ValueError:
                    if not first_parse_failure_reported:
                        errors.append(
                            f"{label}: row {row_index} has non-integer t_ns value: {raw_value!r}"
                        )
                        print_status(
                            "FAIL",
                            f"{label}: row {row_index} has non-integer t_ns value {raw_value!r}",
                        )
                        first_parse_failure_reported = True
                    timestamps_valid = False
                    continue

                if result["min_ts"] is None or current_t_ns < result["min_ts"]:
                    result["min_ts"] = current_t_ns
                if result["max_ts"] is None or current_t_ns > result["max_ts"]:
                    result["max_ts"] = current_t_ns

                if (
                    timestamp_rule == "non_decreasing"
                    and previous_t_ns is not None
                    and current_t_ns < previous_t_ns
                    and not first_order_violation_reported
                ):
                    errors.append(
                        f"{label}: timestamp decreased at row {row_index}: "
                        f"prev={previous_t_ns}, curr={current_t_ns}"
                    )
                    print_status(
                        "FAIL",
                        f"{label}: timestamp decreased at row {row_index}: "
                        f"prev={previous_t_ns}, curr={current_t_ns}",
                    )
                    first_order_violation_reported = True
                    timestamps_valid = False

                previous_t_ns = current_t_ns

            if result["row_count"] >= min_rows:
                print_status(
                    "OK",
                    f"{label}: data rows = {result['row_count']} (minimum {min_rows})",
                )
            else:
                errors.append(
                    f"{label}: data rows {result['row_count']} below minimum {min_rows}"
                )
                print_status(
                    "FAIL",
                    f"{label}: data rows = {result['row_count']} (minimum {min_rows})",
                )

            if result["row_count"] > 0 and timestamps_valid:
                print_status("OK", f"{label}: t_ns values are integers and {timestamp_rule}")
            elif result["row_count"] == 0:
                print_status("FAIL", f"{label}: no data rows to validate timestamps")
                errors.append(f"{label}: no data rows present")

            result["timestamps_valid"] = timestamps_valid and result["row_count"] > 0
            return result, errors
    except OSError as exc:
        errors.append(f"{label}: failed to read file: {exc}")
        print_status("FAIL", f"{label}: failed to read file: {exc}")
        return result, errors


def validate_meta(meta_path, schema):
    errors = []

    try:
        with meta_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except json.JSONDecodeError as exc:
        errors.append(f"meta.json: invalid JSON: {exc}")
        print_status("FAIL", f"meta.json: invalid JSON ({exc})")
        return errors
    except OSError as exc:
        errors.append(f"meta.json: failed to read file: {exc}")
        print_status("FAIL", f"meta.json: failed to read file: {exc}")
        return errors

    if not isinstance(data, dict):
        errors.append("meta.json: root must be a JSON object")
        print_status("FAIL", "meta.json: root must be a JSON object")
        return errors

    missing_fields = [field for field in schema["meta_required_fields"] if field not in data]
    if missing_fields:
        errors.append(f"meta.json: missing keys: {', '.join(missing_fields)}")
        print_status("FAIL", f"meta.json: missing keys: {', '.join(missing_fields)}")
    else:
        print_status("OK", "meta.json: all required keys are present")

    scene_value = data.get("scene")
    if scene_value not in schema["scene_enum"]:
        errors.append(
            f"meta.json: invalid scene {scene_value!r}; allowed: {', '.join(schema['scene_enum'])}"
        )
        print_status(
            "FAIL",
            f"meta.json: invalid scene {scene_value!r}; allowed: {', '.join(schema['scene_enum'])}",
        )
    else:
        print_status("OK", f"meta.json: scene is valid ({scene_value})")

    return errors


def validate_overlap(telemetry_stats, control_stats, errors):
    if telemetry_stats["min_ts"] is None or control_stats["min_ts"] is None:
        print_status(
            "FAIL",
            "time overlap: cannot compute because one or both timestamp ranges are unavailable",
        )
        errors.append("time overlap: timestamp range unavailable")
        return

    overlap_start = max(telemetry_stats["min_ts"], control_stats["min_ts"])
    overlap_end = min(telemetry_stats["max_ts"], control_stats["max_ts"])
    overlap_ns = overlap_end - overlap_start if overlap_start <= overlap_end else 0

    print_status(
        "OK",
        "telemetry range: "
        f"[{telemetry_stats['min_ts']}, {telemetry_stats['max_ts']}]",
    )
    print_status(
        "OK",
        "control range: "
        f"[{control_stats['min_ts']}, {control_stats['max_ts']}]",
    )
    print_status("OK", f"time overlap length (ns): {overlap_ns}")

    if overlap_start <= overlap_end:
        print_status("OK", "time overlap: telemetry and control ranges overlap")
    else:
        errors.append("time overlap: telemetry and control ranges do not overlap")
        print_status("FAIL", "time overlap: telemetry and control ranges do not overlap")


def validate_run(run_path):
    schema = load_schema()
    run_dir = Path(run_path).expanduser()
    errors = []
    warnings = []

    if not run_dir.exists() or not run_dir.is_dir():
        print_status("FAIL", f"run directory does not exist: {run_dir}")
        print("FAIL")
        print("Errors:")
        print(f"- run directory does not exist: {run_dir}")
        return 2

    print_status("OK", f"validating run directory: {run_dir.resolve()}")
    available = check_file_presence(run_dir, schema, errors, warnings)

    telemetry_stats = {"min_ts": None, "max_ts": None}
    control_stats = {"min_ts": None, "max_ts": None}

    if available.get("telemetry.csv"):
        telemetry_stats, telemetry_errors = validate_csv(
            run_dir / "telemetry.csv",
            schema["telemetry_required_columns"],
            schema["min_rows"]["telemetry.csv"],
            schema["timestamp_rule"],
            "telemetry.csv",
        )
        errors.extend(telemetry_errors)

    if available.get("control.csv"):
        control_stats, control_errors = validate_csv(
            run_dir / "control.csv",
            schema["control_required_columns"],
            schema["min_rows"]["control.csv"],
            schema["timestamp_rule"],
            "control.csv",
        )
        errors.extend(control_errors)

    validate_overlap(telemetry_stats, control_stats, errors)

    if available.get("meta.json"):
        errors.extend(validate_meta(run_dir / "meta.json", schema))

    if errors:
        print("FAIL")
        print("Errors:")
        for message in errors:
            print(f"- {message}")
        if warnings:
            print("Warnings:")
            for message in warnings:
                print(f"- {message}")
        return 2

    print("PASS")
    if warnings:
        print("Warnings:")
        for message in warnings:
            print(f"- {message}")
    return 0


def make_sample(output_dir):
    schema = load_schema()
    base_dir = Path(output_dir).expanduser()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = (base_dir / f"run_{timestamp}").resolve()
    run_dir.mkdir(parents=True, exist_ok=False)

    telemetry_path = run_dir / "telemetry.csv"
    control_path = run_dir / "control.csv"
    meta_path = run_dir / "meta.json"

    telemetry_header = schema["telemetry_required_columns"]
    control_header = schema["control_required_columns"]

    telemetry_rows = []
    telemetry_start = 1_000_000_000
    for index in range(schema["min_rows"]["telemetry.csv"]):
        t_ns = telemetry_start + index * 100_000_000
        telemetry_rows.append(
            [
                t_ns,
                25.0330 + index * 0.00001,
                121.5654 + index * 0.00001,
                12.5 + index * 0.1,
                90.0,
                0.0,
                0.0,
                0.5,
                0.0,
                0.0,
                85 - index,
                "AUTO",
                4,
                12,
            ]
        )

    control_rows = []
    control_start = 1_050_000_000
    for index in range(schema["min_rows"]["control.csv"]):
        t_ns = control_start + index * 100_000_000
        control_rows.append([t_ns, 0.5, 0.0, 0.0, 5.0, "AUTO"])

    with telemetry_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(telemetry_header)
        writer.writerows(telemetry_rows)

    with control_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(control_header)
        writer.writerows(control_rows)

    meta_payload = {
        "scene": "campus_indoor",
        "building": "demo_building",
        "floor": "1F",
        "corridor_id": "C01",
        "weather": None,
        "time_of_day": "daytime",
        "schema_version": "v0",
    }
    with meta_path.open("w", encoding="utf-8") as handle:
        json.dump(meta_payload, handle, ensure_ascii=True, indent=2)
        handle.write("\n")

    print_status("OK", f"sample run created: {run_dir}")
    print("Validate it with:")
    print(f"python validate_run.py --run \"{run_dir}\"")
    return 0


def parse_args():
    parser = argparse.ArgumentParser(
        description="Validate a flight run folder against schema_v0.json."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run", help="Path to a run folder to validate.")
    group.add_argument(
        "--make-sample",
        dest="make_sample_dir",
        help="Output directory where a sample run folder will be created.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    try:
        if args.make_sample_dir:
            return make_sample(args.make_sample_dir)
        return validate_run(args.run)
    except FileNotFoundError as exc:
        print_status("FAIL", str(exc))
        return 2


if __name__ == "__main__":
    sys.exit(main())
