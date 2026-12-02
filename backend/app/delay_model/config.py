from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
MODEL_DIR = PACKAGE_DIR / "models"

REQUIRED_MODEL_FILES = ["clf.joblib", "reg.joblib", "calibrator.joblib", "meta.joblib"]
RISK_LOW_MAX = 0.15
RISK_HIGH_MIN = 0.30

EXPECTED_SHA256 = {
    "clf.joblib": "c5dd42fa97ebfb63e1a808e6a269fbad52cc668072099fa410cc7e9d9082fda4",
    "reg.joblib": "7463c3e57a6b1b478181dc3f855b661b05ae9d84cfa85b5ee5cdfb0d9b90a0c9",
    "calibrator.joblib": "0f87955ef1b3b4a28657119e2cd61515cffbb8ae5b2126fd9bd41060c1246cd9",
    "meta.joblib": "a816cde7d24f23dec30e4b87a818e9003b2696e471ff1504e418a00a4e2bd46f",
}


def missing_model_files() -> list[str]:
    return [name for name in REQUIRED_MODEL_FILES if not (MODEL_DIR / name).is_file()]


def model_files_available() -> bool:
    return not missing_model_files()
