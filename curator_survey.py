import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path


QUESTIONS = (
    {'text': 'Насколько удобно создавать заявку на ремонт через бота?', 'kind': 'single',
     'options': ['1', '2', '3', '4', '5', 'Не могу оценить']},
    {'text': 'После запуска бота вам стало проще решать вопросы с ремонтом?', 'kind': 'single',
     'options': ['Намного проще', 'Немного проще', 'Ничего не изменилось', 'Стало сложнее', 'Пока не могу оценить']},
    {'text': 'Какие функции бота реально экономят вам время?', 'kind': 'multiple',
     'options': ['Создание заявки', 'Просмотр заявок', 'Мой парк', 'Геопозиция', 'Документы «ДПС»', 'Другое', 'Ни одна'],
     'exclusive': 6},
    {'text': 'Что сейчас меньше всего устраивает вас в процессе ремонта?', 'kind': 'multiple',
     'options': ['Долго назначают мастера', 'Долго ждём ремонта', 'Непонятно, чем закончилась заявка',
                 'Проблему приходится заявлять повторно', 'Другое', 'Всё устраивает'],
     'exclusive': 5, 'limit': 2},
    {'text': 'Какую задачу вы хотели бы решать через бота, но пока не можете?', 'kind': 'text'},
)
DURATION = 72 * 60 * 60


@contextmanager
def survey_db(folder):
    with closing(sqlite3.connect(Path(folder) / 'curator_survey.sqlite3', timeout=5)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute('CREATE TABLE IF NOT EXISTS campaign (id INTEGER PRIMARY KEY CHECK(id=1), starts INTEGER)')
        conn.execute('''CREATE TABLE IF NOT EXISTS responses (
            chat_id TEXT PRIMARY KEY, name TEXT, username TEXT, darks TEXT, answers TEXT, submitted INTEGER
        )''')
        yield conn


def campaign_status(conn, now):
    row = conn.execute('SELECT starts FROM campaign WHERE id=1').fetchone()
    starts = row['starts'] if row else None
    ends = starts + DURATION if starts is not None else None
    return {'starts': starts, 'ends': ends, 'active': ends is not None and now < ends}


def get_campaign(folder, launch=False):
    now = int(time.time())
    with survey_db(folder) as conn:
        if launch:
            conn.execute('INSERT OR IGNORE INTO campaign(id, starts) VALUES(1, ?)', (now,))
        return campaign_status(conn, now)


def answer_value(step, raw):
    question = QUESTIONS[step]
    if question['kind'] == 'text':
        if not isinstance(raw, str) or len(raw) > 500:
            raise ValueError('Ответ должен быть не длиннее 500 символов.')
        return raw.strip()
    options = question['options']
    if question['kind'] == 'single':
        if type(raw) is not int or not 0 <= raw < len(options):
            raise ValueError('Выберите один вариант.')
        return options[raw]
    if (not isinstance(raw, list) or not raw or len(raw) > question.get('limit', len(options))
            or any(type(i) is not int or not 0 <= i < len(options) for i in raw)
            or len(set(raw)) != len(raw) or (question['exclusive'] in raw and len(raw) != 1)):
        raise ValueError('Проверьте выбранные варианты.')
    return [options[i] for i in raw]


def survey_progress(folder, actor, data):
    now = int(time.time())
    with survey_db(folder) as conn:
        conn.execute('BEGIN IMMEDIATE')
        campaign = campaign_status(conn, now)
        row = conn.execute('SELECT * FROM responses WHERE chat_id=?', (actor['chat_id'],)).fetchone()
        answers = json.loads(row['answers']) if row else []
        if not campaign['active'] or len(answers) == len(QUESTIONS):
            return {**campaign, 'done': len(answers) == len(QUESTIONS)}
        if data.get('action') == 'answer' and data.get('step') == len(answers):
            answers.append(answer_value(len(answers), data.get('answer')))
            submitted = now if len(answers) == len(QUESTIONS) else None
            conn.execute('''INSERT INTO responses VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET name=excluded.name, username=excluded.username,
                darks=excluded.darks, answers=excluded.answers, submitted=excluded.submitted''',
                         (actor['chat_id'], actor['name'], actor['username'], actor['darks'],
                          json.dumps(answers, ensure_ascii=False), submitted))
        done = len(answers) == len(QUESTIONS)
        return {**campaign, 'done': done, 'step': len(answers), 'total': len(QUESTIONS),
                'question': QUESTIONS[len(answers)] if not done else None}


def survey_report(folder):
    with survey_db(folder) as conn:
        state = campaign_status(conn, time.time())
        rows = [dict(row) for row in conn.execute(
            'SELECT * FROM responses WHERE submitted IS NOT NULL ORDER BY submitted DESC, chat_id')]
    counts = [{} for _ in QUESTIONS]
    for row in rows:
        row['answers'] = json.loads(row['answers'])
        for index, value in enumerate(row['answers'][:-1]):
            for label in value if isinstance(value, list) else [value]:
                counts[index][label] = counts[index].get(label, 0) + 1
    return state, rows, counts
