"""Minimal stand-in for Home Assistant template functions."""
import ast
import datetime as _dt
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

    @staticmethod
    def _v(other):
        return other.state if isinstance(other, St) else other

    def __eq__(self, other):
        return self.state == St._v(other)

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return hash(self.state)

    def __float__(self):
        try:
            return float(self.state)
        except (TypeError, ValueError):
            return 0.0

    def __int__(self):
        return int(self.__float__())

class States(dict):

    def __call__(self, x=None):
        if x is None:
            return self
        return self.get(x, St('unknown'))

    def __getitem__(self, x):
        return self.get(x, St('unknown'))

def build_state(values, ages=None, upd_ages=None):
    now = _dt.datetime.now(_dt.timezone.utc)
    ages = ages or {}
    upd_ages = upd_ages or {}
    return States({k: St(v, now - _dt.timedelta(seconds=ages.get(k, 0)), now - _dt.timedelta(seconds=upd_ages.get(k, ages.get(k, 0)))) for k, v in values.items()})

def make_ctx(S, now=None):
    now = now or _dt.datetime.now(_dt.timezone.utc)
    return {'states': S, 'is_state': lambda e, v: str(S[e]) == v, 'state_attr': lambda e, a: None, 'now': lambda: now, 'utcnow': lambda: now.astimezone(_dt.timezone.utc), 'today_at': lambda t: now, 'float': float, 'int': int, 'min': min, 'max': max, 'abs': abs, 'round': round, 'str': str, 'len': len, 'timedelta': _dt.timedelta, 'as_timestamp': as_timestamp, 'timestamp_custom': timestamp_custom}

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
