from pathlib import Path


ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT.parent
MODEL_DIR = APP_DIR / "delay_model" / "models"
DATA = APP_DIR / "data"
AIRPORT_CATALOG_FILE = DATA / "airports.csv"
AIRPORT_CATALOG_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"

RISK_LOW_MAX = 0.15
RISK_HIGH_MIN = 0.30

WEATHER_VARS = [
    "temperature_2m",
    "precipitation",
    "cloud_cover",
    "wind_speed_10m",
    "wind_gusts_10m",
    "weather_code",
]
