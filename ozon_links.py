import re
import sqlite3
from contextlib import closing


def catalog(path, form=None):
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        db.execute('CREATE TABLE IF NOT EXISTS categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE)')
        db.execute('CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY AUTOINCREMENT, category INTEGER NOT NULL REFERENCES categories(id), name TEXT NOT NULL, url TEXT NOT NULL)')
        db.execute('BEGIN')
        if form is not None:
            save(db, form)
        categories = {row['id']: dict(row, products=[]) for row in db.execute('SELECT id, name FROM categories ORDER BY name_key')}
        for row in db.execute('SELECT * FROM products ORDER BY name, id'):
            categories[row['category']]['products'].append(dict(row))
        return list(categories.values())


def save(db, form):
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
        if len(url) > 4096 or not re.fullmatch(r'https://(?:[a-z0-9-]+\.)*ozon\.ru/[^\s\\]+', url, re.I):
            raise ValueError('Вставьте полную ссылку на товар с ozon.ru.')
        args = (name, url, form.get('category'))
        try:
            if key:
                result = db.execute('UPDATE products SET name=?,url=?,category=? WHERE id=?', (*args, key))
            else:
                result = db.execute('INSERT INTO products(name,url,category) VALUES (?,?,?)', args)
        except sqlite3.IntegrityError:
            raise ValueError('Выберите существующую категорию.') from None
    elif action == 'delete_product':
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
