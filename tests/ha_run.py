"""Just enough of Home Assistant's action runner to execute these automations."""
import ha_stub as ha


class Refused(Exception):
    """A device write that Home Assistant rejects, which ends the run."""


class Waiting(Exception):
    """A wait_template that is not true yet, so the run goes no further."""


def render(value, ctx):
    if isinstance(value, str) and ('{{' in value or '{%' in value):
        return ha.native(ha.ENV.from_string(value).render(**ctx))
    return value


def holds(cond, ctx):
    kind = cond['condition']
    if kind == 'or':
        return any(holds(c, ctx) for c in cond['conditions'])
    if kind == 'trigger':
        ids = cond['id'] if isinstance(cond['id'], list) else [cond['id']]
        return ctx['trigger'].get('id') in ids
    if kind == 'state':
        return ctx['states'](cond['entity_id']) == cond['state']
    if kind == 'time':
        clock = ctx['now']().strftime('%H:%M:%S')
        after, before = cond.get('after', '00:00:00'), cond.get('before', '24:00:00')
        return after <= clock < before if after < before else clock >= after or clock < before
    if kind == 'template':
        return render(cond['value_template'], ctx) is True
    if kind == 'numeric_state':
        states = ctx['states']
        read = lambda v: states(v) if isinstance(v, str) else v
        value = read(cond['entity_id'])
        bounds = [(read(cond[k]), k) for k in ('above', 'below') if k in cond]
        if not ha.is_number(value) or not all(ha.is_number(b) for b, _ in bounds):
            return False
        return all(float(value) > float(b) if k == 'above' else float(value) < float(b)
                   for b, k in bounds)
    raise NotImplementedError(kind)


def execute(steps, ctx, calls, refuse):
    for step in steps:
        try:
            perform(step, ctx, calls, refuse)
        except Refused:
            if not step.get('continue_on_error'):
                raise


def perform(step, ctx, calls, refuse):
    if 'variables' in step:
        for key, value in step['variables'].items():
            ctx[key] = render(value, ctx)
    elif 'if' in step:
        met = all(holds(c, ctx) for c in step['if'])
        execute(step['then'] if met else step.get('else', []), ctx, calls, refuse)
    elif 'choose' in step:
        for branch in step['choose']:
            if all(holds(c, ctx) for c in branch['conditions']):
                execute(branch['sequence'], ctx, calls, refuse)
                break
        else:
            execute(step.get('default', []), ctx, calls, refuse)
    elif 'repeat' in step:
        for item in render(step['repeat']['for_each'], ctx):
            execute(step['repeat']['sequence'], dict(ctx, repeat={'item': item}), calls, refuse)
    elif 'wait_template' in step:
        if render(step['wait_template'], ctx) is not True:
            raise Waiting(step['wait_template'])
    elif 'delay' in step:
        if ctx.get('keep_delays'):
            calls.append(('delay', None, step['delay']))
    else:
        target = render(step.get('target', {}).get('entity_id'), ctx)
        data = {k: render(v, ctx) for k, v in step.get('data', {}).items()}
        calls.append((step['action'], target, data))
        if target in refuse:
            raise Refused(target)
        if 'on_call' in ctx:
            ctx['on_call'](step['action'], target, data)


def context(automation, states, now=None, ages=None):
    """The template context of one run, with the automation's own top-level variables."""
    ctx = ha.make_ctx(ha.build_state(states, ages), now)
    for key, value in automation.get('variables', {}).items():
        ctx[key] = render(value, ctx)
    return ctx


def allowed(automation, states, now=None, ages=None, **trigger):
    """Whether the automation's conditions let a run start."""
    ctx = context(automation, states, now, ages)
    ctx['trigger'] = trigger
    return all(holds(c, ctx) for c in automation.get('conditions', []))


def run(automation, states, refuse=(), now=None, fields=None, ages=None, delays=False, on_call=None, **trigger):
    """The service calls one automation or script run makes, as (action, target entity, data)."""
    ctx = context(automation, states, now, ages)
    ctx['trigger'] = trigger
    ctx['keep_delays'] = delays
    if on_call:
        # writes show up in the states that later steps of the same run read
        ctx['on_call'] = lambda action, target, data: on_call(ctx['states'], action, target, data)
    ctx.update(fields or {})
    calls = []
    try:
        execute(automation.get('actions', automation.get('sequence')), ctx, calls, refuse)
    except (Refused, Waiting):
        pass
    return calls


def device(calls):
    return [c for c in calls if c[1] is not None]


def notices(calls):
    return [c[2] for c in calls if c[1] is None]
