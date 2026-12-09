"""Company banking calendar shared by Core and the service process."""
from datetime import timedelta
from pathlib import Path
import yaml

def add_bank_days(start, days, holidays=None):
    if holidays is None:
        process = yaml.safe_load((Path(__file__).resolve().parent.parent/'process/stages.yaml').read_text(encoding='utf-8'))
        holidays = process.get('holidays') or []
    off = {str(d) for d in holidays}
    day = start
    while days > 0:
        day += timedelta(days=1)
        days -= day.weekday() < 5 and day.isoformat() not in off
    return day
