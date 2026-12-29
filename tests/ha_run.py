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
    if kind == 'trigger':
        ids = cond['id'] if isinstance(cond['id'], list) else [cond['id']]
        return ctx['trigger'].get('id') in ids
    if kind == 'state':
        return ctx['states'](cond['entity_id']) == cond['state']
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
            for item in step['repeat']['for_each']:
                execute(step['repeat']['sequence'], dict(ctx, repeat={'item': item}), calls, refuse)
        elif 'wait_template' in step:
            if render(step['wait_template'], ctx) is not True:
                raise Waiting(step['wait_template'])
        elif 'delay' not in step:
            target = render(step.get('target', {}).get('entity_id'), ctx)
            data = {k: render(v, ctx) for k, v in step.get('data', {}).items()}
            calls.append((step['action'], target, data))
            if target in refuse and not step.get('continue_on_error'):
                raise Refused(target)


def run(automation, states, refuse=(), now=None, fields=None, **trigger):
    """The service calls one automation or script run makes, as (action, target entity, data)."""
    ctx = ha.make_ctx(ha.build_state(states), now)
    ctx['trigger'] = trigger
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
