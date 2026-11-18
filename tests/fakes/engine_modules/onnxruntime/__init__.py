"""A fake ``onnxruntime`` for the helper's tests: it only records that it was imported and that telemetry was turned
off, so a test can see the order. See ``fake_record.py`` for what the environment controls."""

import fake_record

if fake_record.fails("ort_import"):
    raise ImportError("fake: onnxruntime is not installed")
fake_record.note("import onnxruntime")


def disable_telemetry_events() -> None:
    if fake_record.fails("ort_call"):
        raise RuntimeError("fake: telemetry could not be turned off")
    fake_record.note("onnxruntime.disable_telemetry_events")
