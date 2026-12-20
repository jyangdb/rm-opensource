"""Headless GitHub Actions script: sync approved leaves from Lark Bitable into calendar/index.html,
calendar/leave.ics, and the Lark Shared Calendar (standard library only)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
INDEX_PATH = ROOT / 'calendar' / 'index.html'
ICS_PATH = ROOT / 'calendar' / 'leave.ics'
ZONE = ZoneInfo('Asia/Hong_Kong')

API_BASE = os.environ.get('LARK_API_BASE', 'https://open.larksuite.com').rstrip('/')
BASE_TOKEN = os.environ.get('LARK_BASE_TOKEN', 'YlTbbBVZZaq108siuW0j0wr1pib')
TABLE_ID = os.environ.get('LARK_TABLE_ID', 'tblGQXAfqrwj0Hyb')
MEMBERS_BASE_TOKEN = os.environ.get('LARK_MEMBERS_BASE_TOKEN', 'KQyobRokdafb4osaccIjbUNtpXe')
MEMBERS_TABLE_ID = os.environ.get('LARK_MEMBERS_TABLE_ID', 'tbl6GLMT1tZGFC1b')
CALENDAR_ID = os.environ.get('LARK_CALENDAR_ID', 'feishu.cn_uQvUqBsRsCgPKvTQNreVUa@group.calendar.feishu.cn')


def normalize_itsc(value) -> str:
    return extract_text(value).strip().lower().split('@')[0].strip()


def extract_user_ids(value) -> list[str]:
    if not value:
        return []
    items = value if isinstance(value, list) else [value]
    out = []
    for item in items:
        if isinstance(item, dict):
            uid = str(item.get('id') or item.get('open_id') or '').strip()
            if uid:
                out.append(uid)
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def extract_departments(value) -> list[str]:
    if not value:
        return []
    if isinstance(value, list):
        return [extract_text(x) for x in value if extract_text(x)]
    t = extract_text(value)
    return [p.strip() for p in t.replace('，', ',').replace('、', ',').split(',') if p.strip()]


def fetch_table_records(api: 'LarkAPI', base_token: str, table_id: str) -> list[dict]:
    items, page_token = [], ''
    while True:
        params = {'page_size': 500}
        if page_token:
            params['page_token'] = page_token
        d = api.req('GET', f'/open-apis/bitable/v1/apps/{base_token}/tables/{table_id}/records', params=params)
        items.extend(d.get('items') or [])
        if not d.get('has_more') or not d.get('page_token'):
            break
        page_token = d['page_token']
    return items


def member_key(name: str) -> str:
    return 'p-' + hashlib.sha256(name.encode()).hexdigest()[:14]


def parse_bitable_date(value) -> str:
    if value is None or value == '':
        return ''
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).astimezone(ZONE).date().isoformat()
    text = str(value).strip()
    if text.isdigit():
        return datetime.fromtimestamp(int(text) / 1000.0, tz=timezone.utc).astimezone(ZONE).date().isoformat()
    return date.fromisoformat(text.replace('/', '-').split('T')[0].split()[0]).isoformat()


def extract_text(value) -> str:
    if value is None:
        return ''
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return ' '.join(
            str(x.get('text') or x.get('name') or '').strip() if isinstance(x, dict) else str(x).strip()
            for x in value
        ).strip()
    if isinstance(value, dict):
        return str(value.get('text') or value.get('name') or '').strip()
    return str(value).strip()


class LarkAPI:
    def __init__(self, app_id: str, app_secret: str):
        self.app_id = app_id
        self.app_secret = app_secret
        self._token = ''

    def token(self) -> str:
        if self._token:
            return self._token
        req = urllib.request.Request(
            f'{API_BASE}/open-apis/auth/v3/tenant_access_token/internal',
            data=json.dumps({'app_id': self.app_id, 'app_secret': self.app_secret}).encode(),
            headers={'Content-Type': 'application/json; charset=utf-8'},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode())
        if payload.get('code') != 0:
            raise RuntimeError(f'Auth failed: {payload}')
        self._token = payload['tenant_access_token']
        return self._token

    def req(self, method: str, path: str, params: dict | None = None, data: dict | None = None) -> dict:
        url = f'{API_BASE}{path}'
        if params:
            url += '?' + urllib.parse.urlencode(params)
        headers = {'Authorization': f'Bearer {self.token()}'}
        body = None
        if data is not None:
            headers['Content-Type'] = 'application/json; charset=utf-8'
            body = json.dumps(data, ensure_ascii=False).encode()
        r = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(r, timeout=25) as resp:
                payload = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f'HTTP {e.code} {method} {path}: {e.read().decode(errors="replace")}') from e
        if payload.get('code') != 0:
            raise RuntimeError(f'API error {method} {path}: {payload}')
        return payload.get('data') or {}


def fold_ics(line: str) -> str:
    chunk, size, out = '', 0, []
    for ch in line:
        b = len(ch.encode('utf-8'))
        if size + b > 75:
            out.append(chunk)
            chunk, size = ' ', 1
        chunk += ch
        size += b
    out.append(chunk)
    return '\r\n'.join(out)


def esc_ics(s: str) -> str:
    return str(s or '').replace('\\', '\\\\').replace('\n', '\\n').replace(',', '\\,').replace(';', '\\;')


def build_ics(version: dict) -> str:
    pmap = {p['id']: p for p in version['people']}
    stamp = datetime.now(ZoneInfo('UTC')).strftime('%Y%m%dT%H%M%SZ')
    lines = [
        'BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//ENTERPRIZE//LeaveCalendar//ZH',
        'CALSCALE:GREGORIAN', 'METHOD:PUBLISH',
        'X-WR-CALNAME:ENTERPRIZE 离校日历', 'X-WR-TIMEZONE:Asia/Hong_Kong',
    ]
    for ev in version['events']:
        if ev.get('type') != 'winter' or ev.get('warning'):
            continue
        p = pmap.get(ev['personId'])
        if not p:
            continue
        start = ev['start']
        back = ev.get('returnDate') or ''
        end_excl = back if (back and back > start) else (date.fromisoformat(start) + timedelta(days=1)).isoformat()
        dept = '/'.join(p.get('departments') or [])
        summary = f"[离校] {p['name']} ({dept})" if dept else f"[离校] {p['name']}"
        desc = f"离校：{ev.get('leave') or '未填'} | 返校：{back or '未填'} | {ev.get('title') or ''}"
        lines.extend([
            'BEGIN:VEVENT',
            f"UID:{ev['id']}@enterprize-calendar",
            f'DTSTAMP:{stamp}',
            f"DTSTART;VALUE=DATE:{start.replace('-', '')}",
            f"DTEND;VALUE=DATE:{end_excl.replace('-', '')}",
            f'SUMMARY:{esc_ics(summary)}',
            f'DESCRIPTION:{esc_ics(desc)}',
            'TRANSP:TRANSPARENT',
            'END:VEVENT',
        ])
    lines.append('END:VCALENDAR')
    return '\r\n'.join(fold_ics(l) for l in lines) + '\r\n'


def main():
    app_id = os.environ.get('LARK_APP_ID', '').strip()
    app_secret = os.environ.get('LARK_APP_SECRET', '').strip()
    if not app_id or not app_secret:
        print('LARK_APP_ID / LARK_APP_SECRET secrets not configured yet; skipping sync.')
        return
    if not INDEX_PATH.exists():
        raise FileNotFoundError(f'Missing {INDEX_PATH}')

    api = LarkAPI(app_id, app_secret)
    by_itsc, by_user = {}, {}
    if MEMBERS_BASE_TOKEN and MEMBERS_TABLE_ID:
        try:
            for row in fetch_table_records(api, MEMBERS_BASE_TOKEN, MEMBERS_TABLE_ID):
                mf = row.get('fields') or {}
                mname = extract_text(mf.get('成员名'))
                if not mname:
                    continue
                info = {'name': mname, 'departments': extract_departments(mf.get('部门'))}
                mitsc = normalize_itsc(mf.get('ITSC账号'))
                if mitsc:
                    by_itsc[mitsc] = info
                for uid in extract_user_ids(mf.get('账号')):
                    by_user[uid] = info
        except RuntimeError as err:
            print(f'Warning: failed to read members table ({err}); falling back to form fields.')

    items = fetch_table_records(api, BASE_TOKEN, TABLE_ID)

    approved = []
    for item in items:
        rid = str(item.get('record_id') or '')
        f = item.get('fields') or {}
        itsc = normalize_itsc(f.get('ITSC账号') or f.get('姓名'))
        matched = by_itsc.get(itsc)
        if not matched:
            for uid in extract_user_ids(f.get('申请人')):
                if uid in by_user:
                    matched = by_user[uid]
                    break
        name = (matched['name'] if matched else '') or extract_text(f.get('姓名')) or itsc
        form_dept = extract_text(f.get('部门'))
        depts = (matched['departments'] if matched and matched.get('departments') else []) or ([form_dept] if form_dept else [])
        dept = ' / '.join(depts) if depts else '未匹配部门'
        status = extract_text(f.get('审批状态'))
        leave = parse_bitable_date(f.get('离校日期'))
        back = parse_bitable_date(f.get('返校日期'))
        reason = extract_text(f.get('事由'))
        ev_id = extract_text(f.get('飞书日程ID'))

        if status == '已通过' and name and (leave or back):
            if CALENDAR_ID and leave:
                end_date = back if (back and back > leave) else (date.fromisoformat(leave) + timedelta(days=1)).isoformat()
                payload = {
                    'summary': f'[离校] {name} ({dept})',
                    'description': f'姓名：{name}\n部门：{dept}\n离校日期：{leave}\n返校日期：{back or "未填"}\n事由：{reason or "无"}\n来源：ENTERPRIZE 离校登记表（{rid}）',
                    'start_time': {'date': leave},
                    'end_time': {'date': end_date},
                    'free_busy_status': 'free',
                    'visibility': 'public',
                }
                new_ev_id = ev_id
                if ev_id:
                    try:
                        api.req('PATCH', f'/open-apis/calendar/v4/calendars/{CALENDAR_ID}/events/{ev_id}', data=payload)
                    except RuntimeError:
                        new_ev_id = ''
                if not new_ev_id:
                    created = api.req('POST', f'/open-apis/calendar/v4/calendars/{CALENDAR_ID}/events', data=payload)
                    new_ev_id = str((created.get('event') or {}).get('event_id') or '')
                if new_ev_id and new_ev_id != ev_id:
                    api.req('PUT', f'/open-apis/bitable/v1/apps/{BASE_TOKEN}/tables/{TABLE_ID}/records/{rid}', data={'fields': {'飞书日程ID': new_ev_id}})
            approved.append({'recordId': rid, 'name': name, 'department': dept, 'leave': leave, 'returnDate': back, 'reason': reason})
        elif CALENDAR_ID and ev_id:
            try:
                api.req('DELETE', f'/open-apis/calendar/v4/calendars/{CALENDAR_ID}/events/{ev_id}')
            except RuntimeError:
                pass
            api.req('PUT', f'/open-apis/bitable/v1/apps/{BASE_TOKEN}/tables/{TABLE_ID}/records/{rid}', data={'fields': {'飞书日程ID': ''}})

    html = INDEX_PATH.read_text(encoding='utf-8')
    m = re.search(r'(<script id="calendar-data" type="application/json">)(.*?)(</script>)', html, re.S)
    if not m:
        raise RuntimeError('Could not locate #calendar-data JSON block in calendar/index.html')
    data = json.loads(m.group(2))
    latest = data['versions'][0]
    latest['events'] = [e for e in latest['events'] if not e.get('approved')]
    p_by_name = {p['name']: p for p in latest['people']}
    for rec in approved:
        name, dept, leave, back, reason, rid = rec['name'], rec['department'], rec['leave'], rec['returnDate'], rec['reason'], rec['recordId']
        p = p_by_name.get(name)
        if not p:
            p = {
                'id': member_key(name), 'name': name, 'departments': [dept],
                'examCount': 0, 'examStatus': '未填考试日期',
                'leave': leave, 'returnDate': back,
                'winterStatus': '已填完整' if (leave and back and back >= leave) else '只填单侧日期',
                'courseList': '', 'coursePaired': False, 'submitted': leave or back,
            }
            latest['people'].append(p)
            p_by_name[name] = p
        start = leave or back
        end = back if (leave and back and back >= leave) else start
        title = '已审批离校（返校日仅作边界）' if (leave and back and back >= leave) else ('已审批离校 · 返校未填' if leave else '已审批返校 · 离校未填')
        if reason:
            title += f' · {reason}'
        latest['events'].append({
            'id': f"{p['id']}-approved-{rid}", 'personId': p['id'], 'type': 'winter',
            'start': start, 'end': end, 'title': title, 'leave': leave, 'returnDate': back,
            'warning': '返校早于离校，待核对' if (leave and back and back < leave) else '',
            'approved': True,
        })
        if latest.get('seasonEnd') and end > latest['seasonEnd']:
            latest['seasonEnd'] = end
    latest['people'].sort(key=lambda x: x['name'])
    cfg = data.setdefault('config', {})
    cfg['syncedAt'] = datetime.now(ZONE).isoformat(timespec='seconds')
    cfg['approvedCount'] = len(approved)

    new_json = json.dumps(data, ensure_ascii=False).replace('<', '\\u003c')
    INDEX_PATH.write_text(html[:m.start(2)] + new_json + html[m.end(2):], encoding='utf-8')
    ICS_PATH.write_text(build_ics(latest), encoding='utf-8')
    print(f'Synced {len(approved)} approved leave records.')


if __name__ == '__main__':
    main()
