"""Per-hall arrival boards: attendance-weighted session rates frozen at a cutoff."""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from .editions import identifier, integer, switch

HALLS = ('east', 'west')
# A hall is sampled enough once sign-backs reach one tenth of its actual attendance.
SAMPLE_TENTHS = 10


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS attendance_session(
        session TEXT PRIMARY KEY, east INTEGER NOT NULL CHECK(east>=1),
        west INTEGER NOT NULL CHECK(west>=1), opened_at INTEGER NOT NULL,
        generation INTEGER NOT NULL, token TEXT NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS attendance_terminal(
        session TEXT NOT NULL REFERENCES attendance_session(session),
        generation INTEGER NOT NULL, at INTEGER NOT NULL,
        PRIMARY KEY(session,generation)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS attendance_signback(
        seq INTEGER PRIMARY KEY,
        session TEXT NOT NULL REFERENCES attendance_session(session),
        slip TEXT NOT NULL, hall TEXT NOT NULL CHECK(hall IN ('east','west')),
        arrived INTEGER NOT NULL CHECK(arrived IN (0,1)),
        at INTEGER NOT NULL, generation INTEGER NOT NULL,
        UNIQUE(session,slip)
    )''')
    db.execute('''CREATE INDEX IF NOT EXISTS signback_tally
        ON attendance_signback(session,generation,hall,at,arrived)''')
    db.execute('''CREATE TABLE IF NOT EXISTS attendance_board(
        session TEXT NOT NULL REFERENCES attendance_session(session),
        cutoff INTEGER NOT NULL, version INTEGER NOT NULL, generation INTEGER NOT NULL,
        through_seq INTEGER NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY(session,cutoff),
        UNIQUE(session,version)
    )''')


def session_row(db, session):
    row = db.execute('SELECT * FROM attendance_session WHERE session=?', (session,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_session', 'Open the attendance session before use')
    return row


def open_session(db, data):
    session = identifier(data['session'], 'session')
    halls = {hall: integer(data[hall], hall, 1) for hall in HALLS}
    at = integer(data['at'], 'at')
    token = payload_hash({'session': session, 'halls': halls, 'at': at})
    existing = db.execute('SELECT * FROM attendance_session WHERE session=?', (session,)).fetchone()
    if existing is not None:
        if existing['token'] != token:
            raise ServiceError(409, 'session_changed', 'Attendance figures were already registered')
        return {'session': session, 'opened': False, 'generation': existing['generation'],
                'east': existing['east'], 'west': existing['west']}
    db.execute('INSERT INTO attendance_session VALUES(?,?,?,?,1,?)',
               (session, halls['east'], halls['west'], at, token))
    db.execute('INSERT INTO attendance_terminal VALUES(?,?,?)', (session, 1, at))
    return {'session': session, 'opened': True, 'generation': 1, **halls}


def rotate(db, data):
    session = identifier(data['session'], 'session')
    expected = integer(data['expected_generation'], 'expected_generation', 1)
    at = integer(data['at'], 'at')
    row = session_row(db, session)
    last = db.execute('SELECT COALESCE(MAX(at),0) AS seen FROM attendance_terminal '
                      'WHERE session=?', (session,)).fetchone()
    if row['generation'] != expected or at < last['seen']:
        raise ServiceError(409, 'stale_terminal', 'Refresh the current terminal generation')
    generation = expected + 1
    db.execute('UPDATE attendance_session SET generation=? WHERE session=?', (generation, session))
    db.execute('INSERT INTO attendance_terminal VALUES(?,?,?)', (session, generation, at))
    return {'session': session, 'generation': generation}


def ingest(db, data):
    session = identifier(data['session'], 'session')
    hall = identifier(data['hall'], 'hall')
    if hall not in HALLS:
        raise ValueError('hall must be east or west')
    slip = identifier(data['slip'], 'slip')
    arrived = switch(data['arrived'], 'arrived')
    at = integer(data['at'], 'at')
    row = session_row(db, session)
    known = db.execute('SELECT hall,arrived,at,generation FROM attendance_signback '
                       'WHERE session=? AND slip=?', (session, slip)).fetchone()
    if known is not None:
        if (known['hall'], bool(known['arrived']), known['at']) != (hall, arrived, at):
            raise ServiceError(409, 'signback_clash', 'A sign-back identifier cannot change content')
        return {'session': session, 'slip': slip, 'hall': known['hall'],
                'generation': known['generation'], 'recorded': False, 'reused': True}
    if at < row['opened_at']:
        raise ServiceError(409, 'signback_before_open', 'Sign-back predates the session opening')
    generation = row['generation']
    db.execute('INSERT INTO attendance_signback(session,slip,hall,arrived,at,generation) '
               'VALUES(?,?,?,?,?,?)', (session, slip, hall, int(arrived), at, generation))
    return {'session': session, 'slip': slip, 'hall': hall,
            'generation': generation, 'recorded': True, 'reused': False}


def tally(db, session, generation, hall, cutoff):
    row = db.execute('''SELECT COUNT(*) AS responses, COALESCE(SUM(arrived),0) AS arrived
        FROM attendance_signback WHERE session=? AND generation=? AND hall=? AND at<=?''',
        (session, generation, hall, cutoff)).fetchone()
    return row['responses'], row['arrived']


def build_board(db, row, cutoff, version):
    session, generation = row['session'], row['generation']
    halls, insufficient = {}, []
    for hall in HALLS:
        responses, arrived = tally(db, session, generation, hall, cutoff)
        attendance = row[hall]
        sufficient = SAMPLE_TENTHS * responses >= attendance
        if not sufficient:
            insufficient.append(hall)
        halls[hall] = {'attendance': attendance, 'responses': responses, 'arrived': arrived,
                       'rate': round(arrived / responses, 5) if responses else None,
                       'coverage': round(responses / attendance, 5), 'sufficient': sufficient}
    overall = {'attendance': sum(row[hall] for hall in HALLS),
               'responses': sum(halls[hall]['responses'] for hall in HALLS),
               'arrived': sum(halls[hall]['arrived'] for hall in HALLS)}
    if all(halls[hall]['responses'] for hall in HALLS):
        # The session rate represents everyone present, so each hall weighs in by
        # its actual attendance, never by how many sign-backs it happened to return.
        estimate = sum(row[hall] * halls[hall]['arrived'] / halls[hall]['responses'] for hall in HALLS)
        overall['rate'] = round(estimate / overall['attendance'], 5)
    else:
        overall['rate'] = None
    if not insufficient:
        conclusion, publishable = 'final', True
    elif len(insufficient) == 1:
        # The opening broadcast needs a board: publish the current proportions with
        # the thin hall flagged, without treating the session figure as settled.
        conclusion, publishable = 'provisional', True
    else:
        conclusion, publishable = 'withhold', False
    through = db.execute('SELECT COALESCE(MAX(seq),0) AS mark FROM attendance_signback '
                         'WHERE session=? AND generation=?', (session, generation)).fetchone()['mark']
    return {'session': session, 'version': version, 'cutoff': cutoff, 'generation': generation,
            'through_seq': through, 'halls': halls, 'overall': overall,
            'insufficient': insufficient, 'publishable': publishable, 'conclusion': conclusion}


def take(db, data):
    session = identifier(data['session'], 'session')
    cutoff = integer(data['cutoff'], 'cutoff')
    row = session_row(db, session)
    existing = db.execute('SELECT body FROM attendance_board WHERE session=? AND cutoff=?',
                          (session, cutoff)).fetchone()
    if existing is not None:
        return {**json.loads(existing['body']), 'created': False}
    version = db.execute('SELECT COALESCE(MAX(version),0)+1 AS next FROM attendance_board '
                         'WHERE session=?', (session,)).fetchone()['next']
    board = build_board(db, row, cutoff, version)
    db.execute('INSERT INTO attendance_board VALUES(?,?,?,?,?,?)',
               (session, cutoff, version, board['generation'], board['through_seq'], encode(board)))
    return {**board, 'created': True}


def read(db, data):
    session = identifier(data['session'], 'session')
    session_row(db, session)
    if 'version' in data and 'cutoff' in data:
        raise ValueError('Use either version or cutoff, not both')
    if 'version' in data:
        clause, key = 'version=?', integer(data['version'], 'version', 1)
    elif 'cutoff' in data:
        clause, key = 'cutoff=?', integer(data['cutoff'], 'cutoff')
    else:
        clause, key = '1=1 ORDER BY version DESC', None
    sql = f'SELECT body FROM attendance_board WHERE session=? AND {clause} LIMIT 1'
    row = db.execute(sql, (session,) if key is None else (session, key)).fetchone()
    if row is None:
        raise ServiceError(404, 'board_missing', 'No arrival board matches the request')
    return json.loads(row['body'])
