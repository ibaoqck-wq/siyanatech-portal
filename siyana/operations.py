"""Local maintenance commands for copies and legacy imports of portal data."""

from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
from time import monotonic

import click
from flask import current_app
from flask.cli import with_appcontext

from .core import APIError, audit, write
from .domain import PHASE_BY_LABEL, SLA_LEVELS, image_bytes, order_number, region_name, school_code, text_field


MAX_IMPORT_BYTES = 32 * 1024 * 1024
MAX_IMPORT_TICKETS = 5_000
MAX_IMPORT_SCHOOLS = 5_000
EXPECTED_TABLES = {'users', 'sessions', 'auth_attempts', 'regions', 'schools', 'tickets', 'ticket_images', 'audit_log'}
LEGACY_FIELDS = {
    'id', 'region', 'school', 'device', 'supervisor', 'sla', 'details', 'image',
    'techComment', 'techImage', 'completedBy', 'status', 'date',
}
LEGACY_PHASES = {
    **PHASE_BY_LABEL,
    'تحت الإجراء': 'open',
    'مغلق من المفتش': 'closed',
}


def _existing_file(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise click.ClickException('Select an existing regular file.')
    return path.resolve()


def _connect_readonly(path):
    connection = sqlite3.connect(_existing_file(path).as_uri() + '?mode=ro', uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA query_only = ON')
    connection.execute('PRAGMA trusted_schema = OFF')
    return connection


def _require_schema(db):
    available = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if db.execute('PRAGMA user_version').fetchone()[0] != 1 or not EXPECTED_TABLES <= available:
        raise click.ClickException('The file does not contain a SiyanaTech database.')


def _verify_copy(db):
    _require_schema(db)
    if [row[0] for row in db.execute('PRAGMA integrity_check')] != ['ok']:
        raise click.ClickException('Database integrity check failed.')
    if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise click.ClickException('Database relationship check failed.')


def _copy_database(source, destination, *, invalidate_sessions):
    source = _existing_file(source)
    destination = Path(destination).expanduser().absolute()
    directory = destination.parent.resolve(strict=True)
    if not directory.is_dir() or directory.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise click.ClickException('Choose a directory without group or public write access.')
    if destination.exists() or destination.is_symlink():
        raise click.ClickException('The destination already exists. Select a new database path.')

    descriptor, name = tempfile.mkstemp(prefix='.siyana-copy-', suffix='.sqlite3', dir=directory)
    os.close(descriptor)
    temporary = Path(name)
    deadline = monotonic() + 90

    def check_deadline(_status, _remaining, _total):
        if monotonic() > deadline:
            raise click.ClickException('Database copy timed out. Retry during a quieter window.')

    try:
        with closing(_connect_readonly(source)) as original, closing(sqlite3.connect(temporary)) as copied:
            _require_schema(original)
            original.backup(copied, pages=256, progress=check_deadline, sleep=0.1)
            copied.execute('PRAGMA trusted_schema = OFF')
            copied.execute('PRAGMA journal_mode = DELETE').fetchone()
            if invalidate_sessions:
                copied.execute('PRAGMA secure_delete = ON')
                with copied:
                    copied.execute('DELETE FROM sessions')
                    copied.execute('DELETE FROM auth_attempts')
            _verify_copy(copied)
        with temporary.open('rb') as file:
            os.fsync(file.fileno())
        # Publish the verified inode atomically without replacing even a concurrently created target.
        os.link(temporary, directory / destination.name, follow_symlinks=False)
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        for suffix in ('', '-journal', '-wal', '-shm'):
            temporary.with_name(temporary.name + suffix).unlink(missing_ok=True)


def _run_copy(source, destination, *, invalidate_sessions=False):
    try:
        _copy_database(source, destination, invalidate_sessions=invalidate_sessions)
    except FileExistsError:
        raise click.ClickException('The destination already exists. Select a new database path.') from None
    except (OSError, sqlite3.Error):
        raise click.ClickException('The database could not be copied. Check the paths, access and free space.') from None


@click.command('backup-db')
@click.argument('destination', type=click.Path(path_type=Path))
@with_appcontext
def backup_db(destination):
    """Copy the configured database to a new private, verified file."""
    _run_copy(current_app.config['DATABASE'], destination)
    click.echo('Backup created with owner-only permissions. Integrity and relationships verified.')


@click.command('restore-db')
@click.argument('source', type=click.Path(path_type=Path))
@click.argument('destination', type=click.Path(path_type=Path))
def restore_db(source, destination):
    """Verify a backup and restore it to a new path for staging."""
    _run_copy(source, destination, invalidate_sessions=True)
    click.echo('Verified copy created and saved sessions cleared. Test it before switching the application database.')


def _unique_object(items):
    parsed = {}
    for key, value in items:
        if key in parsed:
            raise ValueError('Repeated JSON key')
        parsed[key] = value
    return parsed


def _read_bundle(path):
    try:
        with _existing_file(path).open('rb') as file:
            raw = file.read(MAX_IMPORT_BYTES + 1)
        if len(raw) > MAX_IMPORT_BYTES:
            raise click.ClickException('The import file exceeds 32 MiB.')
        return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise click.ClickException('The import file must be readable UTF-8 JSON without repeated keys.') from None


def _legacy_ticket(record, regions):
    if not isinstance(record, dict) or record.keys() - LEGACY_FIELDS:
        raise ValueError('Unknown ticket fields')
    order_id = order_number(text_field(record['id'], 64))
    region = region_name(record['region'])
    school = text_field(record['school'], 180, key=True)
    if school not in regions.get(region, ()):
        raise ValueError('Ticket school is missing from its region')
    device = text_field(record['device'], 120)
    reporter = text_field(record['supervisor'], 120)
    sla = text_field(record['sla'], 8)
    if sla not in SLA_LEVELS:
        raise ValueError('Invalid priority')
    date = text_field(record['date'], 16)
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}', date):
        raise ValueError('Invalid legacy date')
    datetime.strptime(date, '%Y-%m-%d %H:%M')
    images = {'report': image_bytes(record.get('image', '')), 'technician': image_bytes(record.get('techImage', ''))}
    fields = (
        order_id, device, reporter, sla, text_field(record.get('details', ''), 1000, optional=True, multiline=True),
        text_field(record.get('techComment', ''), 4000, optional=True, multiline=True),
        text_field(record.get('completedBy', ''), 120, optional=True), LEGACY_PHASES[record['status']], date.replace(' ', 'T'),
    )
    return (region, school), fields, images


def _parse_bundle(data):
    if (not isinstance(data, dict) or data.keys() != {'version', 'regions', 'tickets'}
            or type(data['version']) is not int or data['version'] != 1
            or not isinstance(data['regions'], dict) or not isinstance(data['tickets'], list)):
        raise click.ClickException('Expected version 1 with only the fields version, regions and tickets.')

    if len(data['regions']) > 500 or len(data['tickets']) > MAX_IMPORT_TICKETS:
        raise click.ClickException('The import exceeds the allowed regions or tickets per file.')
    regions = {}
    region_keys = set()
    count_schools = 0
    for position, (region, schools) in enumerate(data['regions'].items(), start=1):
        try:
            region = region_name(region)
            key = region.casefold()
            if key in region_keys or not isinstance(schools, list):
                raise ValueError('Invalid or repeated region')
            count_schools += len(schools)
            if count_schools > MAX_IMPORT_SCHOOLS:
                raise ValueError('Too many schools')
            names = [text_field(school, 180, key=True) for school in schools]
            codes = [code.casefold() for school in names if (code := school_code(school))]
            if len(set(map(str.casefold, names))) != len(names) or len(set(codes)) != len(codes):
                raise ValueError('Repeated school name or code')
        except (APIError, TypeError, ValueError):
            raise click.ClickException(f'Invalid region or school data at region entry {position}.') from None
        regions[region] = dict.fromkeys(names)
        region_keys.add(key)

    tickets = []
    seen_orders = set()
    for position, record in enumerate(data['tickets'], start=1):
        try:
            ticket = _legacy_ticket(record, regions)
            order_key = ticket[1][0].casefold()
            if order_key in seen_orders:
                raise ValueError('Repeated work order')
            seen_orders.add(order_key)
        except (APIError, KeyError, TypeError, ValueError):
            raise click.ClickException(f'Invalid ticket data at ticket entry {position}.') from None
        tickets.append(ticket)
    return regions, tickets


def _plan(db, regions, tickets):
    """Find reusable active catalog entries and stop before the first conflicting import."""
    region_ids = {}
    school_ids = {}
    for region, schools in regions.items():
        current = db.execute('SELECT id, name, active FROM regions WHERE name = ?', (region,)).fetchone()
        if current and (not current['active'] or current['name'] != region):
            raise click.ClickException('A destination region conflicts with the import.')
        region_ids[region] = current['id'] if current else None
        for school in schools:
            matches = db.execute(
                'SELECT id, name, active FROM schools WHERE region_id = ? AND (name = ? OR code = ?)',
                (region_ids[region], school, school_code(school)),
            ).fetchall()
            if matches and (len(matches) != 1 or not matches[0]['active'] or matches[0]['name'] != school):
                raise click.ClickException('A destination school or code conflicts with the import.')
            school_ids[region, school] = matches[0]['id'] if matches else None
    for position, (_, fields, _) in enumerate(tickets, start=1):
        if db.execute('SELECT 1 FROM tickets WHERE order_id = ?', (fields[0],)).fetchone():
            raise click.ClickException(f'A destination work order conflicts with ticket entry {position}.')
    return region_ids, school_ids


def _apply_bundle(db, regions, tickets, actor):
    _require_schema(db)
    owner = db.execute(
        "SELECT id, username FROM users WHERE username = ? AND active = 1 AND role = 'admin' AND region_id IS NULL",
        (actor,),
    ).fetchone()
    if not owner:
        raise click.ClickException('The import owner must be an active global administrator.')
    region_ids, school_ids = _plan(db, regions, tickets)
    for region, region_id in region_ids.items():
        if region_id is None:
            region_ids[region] = db.execute('INSERT INTO regions(name) VALUES (?)', (region,)).lastrowid
    for key, school_id in school_ids.items():
        if school_id is None:
            region, school = key
            school_ids[key] = db.execute(
                'INSERT INTO schools(region_id, name, code) VALUES (?, ?, ?)',
                (region_ids[region], school, school_code(school)),
            ).lastrowid
    for key, fields, images in tickets:
        ticket_id = db.execute('''
            INSERT INTO tickets(order_id, device, reporter, sla, details, tech_comment, completed_by,
                                phase, created_at, school_id, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (*fields, school_ids[key], owner['id'])).lastrowid
        for slot, image in images.items():
            if image:
                db.execute('INSERT INTO ticket_images(ticket_id, slot, data) VALUES (?, ?, ?)', (ticket_id, slot, image))
    audit('LEGACY_IMPORT', details=f"Tickets: {len(tickets)}. Regions: {len(regions)}. Owner: {owner['username']}.")


@click.command('migrate-legacy')
@click.argument('source', type=click.Path(path_type=Path))
@click.option('--apply', is_flag=True, help='Write the validated import in one transaction.')
@click.option('--actor', help='Active global administrator responsible for the imported tickets.')
@with_appcontext
def migrate_legacy(source, apply, actor):
    """Validate an offline version 1 export. Writes require explicit approval."""
    if apply and not actor:
        raise click.UsageError('Use --actor with --apply to identify the responsible administrator.')
    try:
        regions, tickets = _parse_bundle(_read_bundle(source))
        if apply:
            with write() as db:
                _apply_bundle(db, regions, tickets, actor)
        else:
            with closing(_connect_readonly(current_app.config['DATABASE'])) as db:
                db.execute('BEGIN')
                _require_schema(db)
                _plan(db, regions, tickets)
    except (OSError, sqlite3.Error):
        raise click.ClickException('Database rejected the operation. Verify the initialized database and import scope.') from None
    counts = f'{len(regions)} regions, {sum(map(len, regions.values()))} schools, {len(tickets)} work orders.'
    click.echo(('Migration completed. ' if apply else 'Validation only, no rows written. ') + counts)


def register_cli(app):
    app.cli.add_command(backup_db)
    app.cli.add_command(restore_db)
    app.cli.add_command(migrate_legacy)
