"""Minimal stand-in for Home Assistant template functions."""
import ast
import datetime as _dt
import math
from zoneinfo import ZoneInfo
import yaml
from jinja2 import Environment
LDN = ZoneInfo('Europe/London')
ENV = Environment()
ENV.filters['bool'] = lambda v: str(v).strip().lower() in ('true', '1', 'yes', 'on')
ENV.filters['timestamp_custom'] = lambda v, fmt='%Y-%m-%d', local=True, default=0: timestamp_custom(v, fmt, local, default)

def as_timestamp(value, default=0):
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, _dt.datetime):
        return value.timestamp()
    try:
        return _dt.datetime.fromisoformat(str(value).strip().replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return float(default)

def timestamp_custom(value, fmt='%Y-%m-%d', local=True, default=0):
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return str(default)
    d = _dt.datetime.fromtimestamp(ts, tz=_dt.timezone.utc)
    if local:
        d = d.astimezone(LDN)
    return d.strftime(fmt)

_NO_DEFAULT = object()

def _convert(kind, value, default):
    """As Home Assistant: an unreadable value takes the default, or is an error."""
    try:
        return kind(float(value))
    except (TypeError, ValueError, OverflowError):
        if default is _NO_DEFAULT:
            raise ValueError(f'{kind.__name__} got invalid input {value!r} but no default was specified')
        return default

def to_float(value, default=_NO_DEFAULT):
    return _convert(float, value, default)

def to_int(value, default=_NO_DEFAULT):
    return _convert(int, value, default)

def is_number(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False

ENV.filters['float'] = to_float
ENV.filters['int'] = to_int

def native(s):
    s = str(s).strip()
    try:
        return ast.literal_eval(s)
    except (ValueError, SyntaxError):
        return s

class St:

    def __init__(self, v, last_changed=None, last_updated=None):
        self.state = v
        self.last_changed = last_changed or _dt.datetime.now(_dt.timezone.utc)
        self.last_updated = last_updated or self.last_changed

    def __str__(self):
        return str(self.state)

    def __repr__(self):
        return f'St({self.state!r})'

class States(dict):
    """As Home Assistant: states('x') is a string, states['x'] the state object
    or None for an entity that does not exist."""

    def __call__(self, x):
        entity = self[x]
        return 'unknown' if entity is None else str(entity.state)

    def __getitem__(self, x):
        return self.get(x)

def build_state(values, ages=None, upd_ages=None):
    now = _dt.datetime.now(_dt.timezone.utc)
    ages = ages or {}
    upd_ages = upd_ages or {}
    return States({k: St(v, now - _dt.timedelta(seconds=ages.get(k, 0)), now - _dt.timedelta(seconds=upd_ages.get(k, ages.get(k, 0)))) for k, v in values.items()})

def make_ctx(S, now=None):
    now = (now or _dt.datetime.now(_dt.timezone.utc)).astimezone(LDN)

    def today_at(t='00:00'):
        hour, minute = (int(part) for part in str(t).split(':')[:2])
        return now.replace(hour=hour, minute=minute, second=0, microsecond=0)

    return {'states': S, 'is_state': lambda e, v: S(e) == v, 'has_value': lambda e: S(e) not in ('unknown', 'unavailable'), 'state_attr': lambda e, a: None, 'now': lambda: now, 'utcnow': lambda: now.astimezone(_dt.timezone.utc), 'today_at': today_at, 'float': to_float, 'int': to_int, 'is_number': is_number, 'min': min, 'max': max, 'abs': abs, 'round': round, 'str': str, 'len': len, 'timedelta': _dt.timedelta, 'as_timestamp': as_timestamp, 'timestamp_custom': timestamp_custom}

def load_spec(path):
    raw = open(path, encoding='utf-8').read()
    doc = yaml.safe_load(raw)
    actions = doc.get('actions', doc.get('action'))
    return (raw, doc, actions)

def render_vars(vars_block, S, now=None):
    ctx = make_ctx(S, now)
    errors = []
    for k, v in vars_block.items():
        if not isinstance(v, str):
            ctx[k] = v
            continue
        try:
            ctx[k] = native(ENV.from_string(v).render(**ctx))
        except Exception as e:
            ctx[k] = f'<ERR {type(e).__name__}: {e}>'
    for k, v in ctx.items():
        if isinstance(v, str) and v.startswith('<ERR '):
            errors.append((k, v))
    return (ctx, errors)
