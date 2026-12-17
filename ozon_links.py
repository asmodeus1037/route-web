import re
import json
from html.parser import HTMLParser
from urllib.parse import urljoin

import requests
import sqlite3
from contextlib import closing


def product_url(url):
    if len(url) > 4096 or not re.fullmatch(r'https://(?:[a-z0-9-]+\.)*ozon\.ru/[^\s\\]+', url, re.I):
        raise ValueError('Вставьте полную ссылку на товар с ozon.ru.')
    return url


def photo_url(url):
    if not url or re.fullmatch(r'https://(?:[a-z0-9-]+\.)*ozone?\.ru/[^\s\\]+', url, re.I):
        return url
    if len(url) <= 350000 and re.fullmatch(r'data:image/jpeg;base64,[A-Za-z0-9+/]+=*', url):
        return url
    raise ValueError('Выберите другое фото или вставьте ссылку на изображение Озона.')


class ProductMeta(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}

    def handle_starttag(self, tag, attrs):
        if tag == 'meta':
            values = dict(attrs)
            self.fields[values.get('property')] = values.get('content') or ''


def preview(url):
    for _ in range(4):
        if not re.match(r'https://(?:www\.|m\.)?ozon\.ru/', url, re.I):
            return {}
        with requests.get(product_url(url), timeout=(2, 3), stream=True, allow_redirects=False) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers['Location'])
                continue
            response.raise_for_status()
            parser = ProductMeta()
            for index, chunk in enumerate(response.iter_content(16384)):
                parser.feed(chunk.decode('utf8', errors='ignore'))
                if b'</head>' in chunk or index >= 24:
                    break
            return {'name': parser.fields.get('og:title', '')[:160],
                    'photo': photo_url(parser.fields.get('og:image', ''))}
    return {}


def catalog(path, form=None, actor='', stamp='', master=False):
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        db.execute('CREATE TABLE IF NOT EXISTS categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE)')
        db.execute('CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY AUTOINCREMENT, category INTEGER NOT NULL REFERENCES categories(id), name TEXT NOT NULL, url TEXT NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        db.execute("""CREATE TABLE IF NOT EXISTS product_info (
            product INTEGER PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
            favorite INTEGER DEFAULT 0, photo TEXT DEFAULT '', links TEXT DEFAULT '[]')""")
        db.execute("""CREATE TABLE IF NOT EXISTS shopping (
            id INTEGER PRIMARY KEY AUTOINCREMENT, product INTEGER UNIQUE REFERENCES products(id),
            note TEXT, qty INTEGER, author TEXT NOT NULL, created TEXT NOT NULL,
            token TEXT UNIQUE, done INTEGER DEFAULT 0)""")
        if master:
            if form is not None:
                note = form.get('note', '').strip()
                token = form.get('token', '')
                if not 1 <= len(note) <= 1500 or not re.fullmatch('[a-f0-9]{32}', token):
                    raise ValueError('Напишите, что нужно заказать.')
                db.execute("""INSERT INTO shopping(note,author,created,token) VALUES (?,?,?,?)
                              ON CONFLICT(token) DO NOTHING""", (note, actor, stamp, token))
            return db.execute('SELECT * FROM shopping WHERE author=? AND token IS NOT NULL ORDER BY id DESC LIMIT 10', (actor,)).fetchall()
        if form is not None:
            save(db, form, actor, stamp)
            return
        categories = {row['id']: dict(row, products=[]) for row in db.execute('SELECT id, name FROM categories ORDER BY name_key')}
        for row in db.execute("""SELECT p.*, i.favorite, i.photo, i.links, s.qty, s.id AS entry
                               FROM products p LEFT JOIN product_info i ON i.product=p.id
                               LEFT JOIN shopping s ON s.product=p.id ORDER BY coalesce(i.favorite,0) DESC, p.name"""):
            categories[row['category']]['products'].append(dict(row, links=json.loads(row['links'] or '[]')))
        requests_list = db.execute('SELECT * FROM shopping WHERE done=0 AND token IS NOT NULL ORDER BY id DESC').fetchall()
        return list(categories.values()), requests_list


def save(db, form, actor, stamp):
    action = form.get('action')
    name = form.get('name', '').strip()
    key = form.get('id', '')
    if action in ('category', 'product') and not 1 <= len(name) <= 160:
        raise ValueError('Введите название длиной до 160 символов.')
    if action == 'category':
        try:
            args = (name, name.casefold())
            if key:
                result = db.execute('UPDATE categories SET name=?, name_key=? WHERE id=?', (*args, key))
            else:
                result = db.execute('INSERT INTO categories(name,name_key) VALUES (?,?)', args)
        except sqlite3.IntegrityError:
            raise ValueError('Такая категория уже есть.') from None
    elif action == 'product':
        url = form.get('url', '').strip()
        product_url(url)
        links = list(dict.fromkeys(product_url(link.strip()) for link in form.get('links', '').splitlines()
                                   if link.strip() and link.strip() != url))
        photo = photo_url(form.get('photo', '').strip())
        args = (name, url, form.get('category'))
        try:
            if key:
                result = db.execute('UPDATE products SET name=?,url=?,category=? WHERE id=?', (*args, key))
            else:
                result = db.execute('INSERT INTO products(name,url,category) VALUES (?,?,?)', args)
        except sqlite3.IntegrityError:
            raise ValueError('Выберите существующую категорию.') from None
        if result.rowcount:
            db.execute("""INSERT INTO product_info(product,photo,links) VALUES (?,?,?)
                          ON CONFLICT(product) DO UPDATE SET photo=excluded.photo, links=excluded.links""",
                       (key or result.lastrowid, photo, json.dumps(links)))
    elif action == 'favorite':
        result = db.execute("""INSERT INTO product_info(product,favorite) SELECT id,? FROM products WHERE id=?
                               ON CONFLICT(product) DO UPDATE SET favorite=excluded.favorite""",
                            (int(form.get('value') == '1'), key))
    elif action == 'buy':
        qty = form.get('qty', '')
        if not re.fullmatch('[1-9][0-9]{0,4}', qty):
            raise ValueError('Введите количество от 1 до 99999.')
        if form.get('entry'):
            result = db.execute('UPDATE shopping SET qty=? WHERE id=? AND product=?', (qty, form['entry'], key))
        else:
            result = db.execute("""INSERT OR IGNORE INTO shopping(product,qty,author,created)
                                   SELECT id,?,?,? FROM products WHERE id=?""", (qty, actor, stamp, key))
            if not result.rowcount:
                raise ValueError('Товар уже добавлен или удалён. Проверьте список.')
    elif action == 'done':
        result = db.execute('UPDATE shopping SET done=1,product=NULL WHERE id=? AND done=0', (key,))
    elif action == 'delete_product':
        if db.execute('SELECT 1 FROM shopping WHERE product=?', (key,)).fetchone():
            raise ValueError('Сначала уберите товар из списка покупок.')
        result = db.execute('DELETE FROM products WHERE id=?', (key,))
    elif action == 'delete_category':
        try:
            result = db.execute('DELETE FROM categories WHERE id=?', (key,))
        except sqlite3.IntegrityError:
            raise ValueError('Сначала перенесите или удалите товары этой категории.') from None
    else:
        raise ValueError('Неизвестное действие.')
    if not result.rowcount:
        raise ValueError('Эту запись уже удалили. Обновите страницу.')
