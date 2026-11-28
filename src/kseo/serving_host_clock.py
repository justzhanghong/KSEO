"""Owned-backend HTTP Date calibration, separate from NFS worker status latency."""
from pathlib import Path
import base64
import email.utils
import hashlib
import json
import math
import time
import urllib.parse
import urllib.request


PROFILE = 'owned_backend_http_date_v1'


def policy(value):
    assert value['profile'] == PROFILE
    parsed = urllib.parse.urlsplit(value['health_url'])
    assert parsed.scheme in ('http','https') and parsed.netloc and not parsed.username and not parsed.password
    for key in ('max_abs_offset_seconds','max_offset_change_seconds','max_uncertainty_seconds'):
        assert type(value[key]) in (int,float) and math.isfinite(value[key]) and value[key] > 0
    assert value['max_uncertainty_seconds'] >= 2
    return value


def asset(path):
    path = Path(path).resolve()
    return dict(path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def read_checked(value):
    path = Path(value['path'])
    assert path.is_absolute() and asset(path) == value
    return json.loads(path.read_text())


def capture(url, path):
    path = Path(path)
    assert not path.exists()
    value = dict(schema='owned_backend_clock_capture_v1',url=url,
                 controller_start_wall=time.time(),controller_start_monotonic=time.monotonic())
    try:
        with urllib.request.urlopen(url,timeout=15) as response:
            raw = response.read()
            value.update(http_status=response.status,headers=list(response.headers.items()),
                         body_base64=base64.b64encode(raw).decode(),body_sha256=hashlib.sha256(raw).hexdigest())
    except Exception as error:
        value['error'] = type(error).__name__+': '+str(error)
        raise
    finally:
        value.update(controller_end_wall=time.time(),controller_end_monotonic=time.monotonic())
        path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
    assert value['http_status'] == 200
    return asset(path)


def bounds(item, configured, *, max_local_clock_change_seconds):
    configured = policy(configured)
    value = read_checked(item)
    assert value['schema'] == 'owned_backend_clock_capture_v1' and value['url'] == configured['health_url']
    assert value['http_status'] == 200
    raw = base64.b64decode(value['body_base64'],validate=True)
    assert hashlib.sha256(raw).hexdigest() == value['body_sha256']
    dates = [text for name,text in value['headers'] if name.lower() == 'date']
    assert len(dates) == 1
    stamp = email.utils.parsedate_to_datetime(dates[0])
    assert stamp.tzinfo is not None
    fields = ('controller_start_wall','controller_end_wall','controller_start_monotonic','controller_end_monotonic')
    assert all(type(value[k]) in (int,float) and math.isfinite(value[k]) for k in fields)
    wall = value['controller_end_wall']-value['controller_start_wall']
    mono = value['controller_end_monotonic']-value['controller_start_monotonic']
    assert wall >= 0 and mono >= 0 and abs(wall-mono) <= max_local_clock_change_seconds
    # Date has second granularity; allow two seconds for Uvicorn header caching.
    result = [stamp.timestamp()-value['controller_end_wall'],stamp.timestamp()+2-value['controller_start_wall']]
    assert all(abs(n) <= configured['max_abs_offset_seconds'] for n in result), 'Host offset outside predeclared bounds'
    assert result[1]-result[0] <= configured['max_uncertainty_seconds'], 'Host clock uncertainty exceeds policy'
    return result


def paired(before, after, configured, *, max_local_clock_change_seconds):
    first, last = read_checked(before), read_checked(after)
    assert last['controller_start_monotonic'] >= first['controller_end_monotonic']
    left = bounds(before,configured,max_local_clock_change_seconds=max_local_clock_change_seconds)
    right = bounds(after,configured,max_local_clock_change_seconds=max_local_clock_change_seconds)
    assert abs(sum(left)/2-sum(right)/2) <= configured['max_offset_change_seconds'], 'Host clock drift exceeds policy'
    return dict(before=left,after=right,lower=min(left[0],right[0]),upper=max(left[1],right[1]),profile=PROFILE)
