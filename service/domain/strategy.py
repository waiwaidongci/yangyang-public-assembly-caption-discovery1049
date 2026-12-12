"""Decision inputs, operator previews, and the service-specific policy."""
import unicodedata
from math import log
from . import events
from .editions import identifier, identifiers, integer, switch


def text(value, label, limit=120):
    if not isinstance(value, str):
        raise ValueError(f'{label} must be text')
    clean = ' '.join(unicodedata.normalize('NFKC', value).strip().casefold().split())
    if not 1 <= len(clean) <= limit:
        raise ValueError(f'{label} must contain 1–{limit} characters')
    return clean


def integer_field(record, key, maximum, minimum=0):
    return integer(record[key], key, minimum, maximum)


def window(data):
    start = integer_field(data, 'from', 86400)
    end = integer_field(data, 'until', 86400)
    if start >= end:
        raise ValueError('until must follow from')
    return start, end


def settings(data):
    return {'holdout_bp': integer(data.get('holdout_bp', 0), 'holdout_bp', 0, 10000),
            'min_sample': integer(data.get('min_sample', 3), 'min_sample', 1, 500),
            'budget': integer(data.get('budget', 180), 'budget', 1, 3600),
            'scope_floor': integer(data.get('scope_floor', 2), 'scope_floor', 1, 30)}


def assignment_key(request):
    ctx = request['input']
    return request['scope'] + ':' + ctx.get('subject', request['receipt'])


def segment(request):
    return request['segment']


def lease(request, assignment, current):
    return None


def choice(key, score, reason, **details):
    return {'key': key, 'score': round(score, 5), 'reason': reason, **details}


def score_order(options):
    return sorted(options, key=lambda row: (-row['score'], row['key']))


def key_and_label(data):
    return {'key': identifier(data['key'], 'key'), 'label': text(data['label'], 'label')}


def preview(data):
    """Compare inputs without recording real exposures or traffic leases."""
    context_values = context(data['context'])
    options = data['entries']
    if not isinstance(options, list) or not 1 <= len(options) <= 40:
        raise ValueError('entries must contain 1–40 candidate objects')
    candidates, observation_states = {}, {}
    for item in options:
        if not isinstance(item, dict):
            raise ValueError('Each entry must be an object')
        normalized = option(item)
        key = normalized['key']
        if key in candidates:
            raise ValueError('Candidate key is duplicated')
        candidates[key] = normalized
        proposed = item.get('frame')
        if proposed is None:
            observation_states[key] = {'state': 'missing', 'values': {}}
            continue
        if not isinstance(proposed, dict) or not isinstance(proposed.get('payload'), dict):
            raise ValueError('A frame needs a schema version and payload')
        schema = integer(proposed['schema'], 'schema', 1, 99)
        try:
            values = observation(schema, proposed['payload'])
        except (KeyError, TypeError, ValueError):
            observation_states[key] = {'state': 'invalid', 'values': {}}
        else:
            observation_states[key] = {'state': 'fresh', 'values': values, 'schema': schema}
    baseline = identifier(data['baseline'], 'baseline')
    if baseline not in candidates:
        raise ValueError('baseline must identify a candidate')
    config = {'settings': settings(data), 'baseline': baseline, 'entries': candidates}
    order = select(config, context_values, observation_states, {}, integer(data.get('bucket', 0), 'bucket', 0, 9999))
    return {'results': order, 'missing': sorted(set(candidates) - {item['key'] for item in order}),
            'states': {key: frame['state'] for key, frame in observation_states.items()}}


LABELS = ('topic_read', 'left_after_open')
WINDOW = 420
SHADOW = False
ACTIONS = dict(stage='stage-caption-topic-edition', publish='publish-caption-topic-edition', bind='bind-minutes-exporter',
               observe='ingest-topic-minute-stats', decide='suggest-caption-topic', feedback='record-topic-result')


def option(data):
    return {**key_and_label(data), 'topics': identifiers(data['topics'],'topics'),
            'channels': identifiers(data['channels'],'channels'), 'language': identifier(data['language'],'language'),
            'min_seconds': integer_field(data,'min_seconds',3600,1), 'outreach': integer_field(data,'outreach',100)}


def observation(schema, data):
    if schema not in (1,2):
        raise ValueError('Unsupported minutes schema')
    keys = ('seen','distinct','line_total','timed','suppressed')
    result = {key:integer_field(data,key,100000) for key in keys}
    result['duplicate'] = integer_field(data,'duplicate',100000) if schema == 2 else result['seen']-result['distinct']
    return result


def context(data):
    seen = data.get('previous', [])
    return {'segment':identifier(data['channel'],'channel'), 'wanted':identifiers(data['wanted'],'wanted'),
            'languages':identifiers(data['languages'],'languages'), 'seconds':integer_field(data,'seconds',3600,1),
            'previous':identifiers(seen,'previous') if seen else []}


def invariant(row, frame, query):
    if frame['state'] != 'fresh':
        return ['topic_counters_unavailable']
    counts = frame['values']
    issues = []
    if counts['seen'] != counts['distinct'] + counts['duplicate'] or counts['duplicate'] < 0:
        issues.append('reader_cardinality')
    if counts['timed'] + counts['suppressed'] != counts['line_total']:
        issues.append('segment_coverage')
    if counts['line_total'] and 2 * counts['timed'] < counts['line_total']:
        issues.append('caption_coverage_low')
    return issues


def select(active, ask, sources, history, bucket):
    output = []
    for key,row in active['entries'].items():
        feed = sources[key]
        if (key in ask['previous'] or row['language'] not in ask['languages'] or ask['segment'] not in row['channels'] or
                row['min_seconds'] > ask['seconds'] or invariant(row, feed, ask)):
            continue
        common = len(set(row['topics']).intersection(ask['wanted']))
        if common == 0:
            continue
        attempts = feed['values']['distinct']
        sample = history.get(key, {}).get('all', {})
        completion = events.rate(sample, LABELS, 1, 1)
        explore = row['outreach'] / (1 + log(attempts+1)) if bucket < active['settings']['holdout_bp'] else 0
        score = 40 * common + 35 * completion + explore - 5*ask['languages'].index(row['language'])
        output.append(choice(key, score, 'explored_topic' if explore else 'matched_topic',
                             distinct_readers=attempts, completion=round(completion,5), language=row['language']))
    return score_order(output)
