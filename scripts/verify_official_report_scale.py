"""Export real App UI-test attachments and verify portrait/native-landscape geometry."""
from pathlib import Path
import argparse
import hashlib
import json
import math
import os
import re
import shutil
import struct

NAMES = ("RouteReport.png", "RouteReportLandscape.png", "RouteReportLandscapeScrolled.png",
         "OfficialReportScale-observations.json")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def attachment_records(value):
    if isinstance(value, dict):
        if "exportedFileName" in value:
            yield value
        for child in value.values():
            yield from attachment_records(child)
    elif isinstance(value, list):
        for child in value:
            yield from attachment_records(child)


def export(attachment_dir, output_dir):
    records = []
    for manifest in attachment_dir.rglob("manifest.json"):
        for record in attachment_records(json.loads(manifest.read_text())):
            record = dict(record, base=manifest.parent)
            records.append(record)
    assert records, "xcresult attachment manifest is missing"
    for name in NAMES:
        matching = [record for record in records
                    if record.get("suggestedHumanReadableName") in (name, Path(name).stem)
                    or record.get("name") in (name, Path(name).stem)]
        if not matching:
            # Xcode may append a UUID or replace punctuation in the display name.
            needle = re.sub(r"[^a-z0-9]", "", name.lower())
            matching = [record for record in records if
                        re.sub(r"[^a-z0-9]", "", str(record.get("suggestedHumanReadableName", "")).lower())
                        .startswith(needle)]
        assert len(matching) == 1, (name, matching)
        record = matching[0]
        source = record["base"] / record["exportedFileName"]
        assert source.is_file(), source
        shutil.copyfile(source, output_dir / name)


def number(record, name):
    value = record.get(name)
    assert not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value), (name, value)
    return value


def verify(output_dir):
    observations = json.loads((output_dir / NAMES[-1]).read_text())
    official_url = os.environ["NODEQUALITY_REPORT_URL"]
    for stage in ("portrait", "landscape", "landscape_scrolled", "portrait_restored"):
        record = observations[stage]
        assert record["url"] == official_url and record["ready"] is True, stage
        width, height = number(record, "viewport_width"), number(record, "viewport_height")
        content, zoom = number(record, "content_css_width"), number(record, "page_zoom")
        assert width > 0 and height > 0 and content >= 900, (stage, record)
        assert number(record, "wrapper_width") >= 900, stage
        assert number(record, "report_text_length") > 1000, stage
        assert record["document_ready_state"] == "complete", stage
        if stage.startswith("portrait"):
            assert record["orientation"] == "portrait" and width < height, stage
            assert 0 < zoom < 1 and abs(zoom - min(1, width / content)) < 0.015, stage
            assert number(record, "wrapper_projected_width") <= width + 3, (stage, record)
        else:
            assert record["orientation"] == "landscape" and width > height, stage
            assert abs(zoom - 1) < 0.001, stage
            assert number(record, "horizontal_scroll_extent") > 10, (stage, record)
    assert number(observations["landscape_scrolled"], "horizontal_scroll_offset") > (
        number(observations["landscape"], "horizontal_scroll_offset") + 10), "Wide report must actually scroll horizontally"
    sequences = [number(observations[stage], "measurement_sequence")
                 for stage in ("portrait", "landscape", "landscape_scrolled", "portrait_restored")]
    assert sequences[0] < sequences[1] == sequences[2] < sequences[3], ("Stale orientation sample", sequences)
    screenshots = {}
    for name in NAMES[:3]:
        path = output_dir / name
        data = path.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", name
        width, height = struct.unpack(">II", data[16:24])
        if name == "RouteReport.png":
            assert width < height, name
        else:
            assert width > height, name
        screenshots[name] = {"sha256": sha(path), "bytes": len(data), "width": width, "height": height}
    result = {"schema": 1, "kind": "nodequality_official_report_orientation",
              "source": "ios_simulator_app_wkwebview", "official_report_url": official_url,
              "commit": os.environ["GITHUB_SHA"], "run_id": os.environ["GITHUB_RUN_ID"],
              "launch_argument": "--official-report-preview", "screenshots": screenshots,
              "observations_sha256": sha(output_dir / NAMES[-1]), **observations}
    (output_dir / "OfficialReportScale.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("attachment_directory", type=Path)
    parser.add_argument("output_directory", type=Path)
    args = parser.parse_args()
    export(args.attachment_directory, args.output_directory)
    verify(args.output_directory)
