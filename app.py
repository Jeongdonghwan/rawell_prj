"""카페형 커뮤니티 사이트 — Flask + SQLite 단일 파일.

실행:        python app.py                       (개발 서버 http://127.0.0.1:5050, 포트 변경은 환경변수 PORT)
관리자 생성: python app.py admin <아이디> [비밀번호]   (비밀번호 생략 시 입력창)
"""
import io
import os
import re
import secrets
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import uuid
from functools import wraps
from html import escape
from html.parser import HTMLParser

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for, jsonify
from markupsafe import Markup
from werkzeug.datastructures import FileStorage
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get('CAFE_DB') or os.path.join(BASE, 'instance', 'cafe.db')
UPLOAD = os.path.join(BASE, 'static', 'uploads')
os.makedirs(os.path.dirname(DB), exist_ok=True)
os.makedirs(UPLOAD, exist_ok=True)

PER = 20
DEFAULTS = {
    'site_name': '대한민국 100대 에스테틱 스파',
    'tagline': '에스테틱 살롱 대표 브랜드',
    'intro': '',
    'best_title': '이달의 추천 베스트 샵!',
    'color': '#c2456a',
    # 대문 이미지를 올리지 않았을 때 나오는 기본 대문의 문구
    'cover_phone': '010-7389-7271',
    'banned': '',
}
POS = {
    'title': 'PC 타이틀 배너 (1장)',
    'cover': '메인 대문 이미지',
    'best': '추천 베스트 샵 배너',
    'mcover': '모바일 커버 (1장)',
    'profile': '프로필 이미지 (1장)',
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS user(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw TEXT NOT NULL, nick TEXT UNIQUE NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', is_admin INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS board_group(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, ord INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS board(
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES board_group(id), name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'list', admin_only INTEGER NOT NULL DEFAULT 0,
  hidden INTEGER NOT NULL DEFAULT 0, main_slot INTEGER NOT NULL DEFAULT 0, ord INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS post(
  id INTEGER PRIMARY KEY, board_id INTEGER NOT NULL REFERENCES board(id),
  user_id INTEGER NOT NULL REFERENCES user(id), title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
  notice INTEGER NOT NULL DEFAULT 0, views INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS post_image(
  id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES post(id) ON DELETE CASCADE, file TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS comment(
  id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES post(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES user(id), body TEXT NOT NULL,
  created TEXT NOT NULL DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS banner(
  id INTEGER PRIMARY KEY, pos TEXT NOT NULL, image TEXT NOT NULL, link TEXT NOT NULL DEFAULT '',
  ord INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS setting(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS post_board ON post(board_id, id);
CREATE TABLE IF NOT EXISTS visit(
  day TEXT NOT NULL, vid TEXT NOT NULL, uid INTEGER, hits INTEGER NOT NULL DEFAULT 0, seen INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(day, vid));
CREATE TABLE IF NOT EXISTS board_view(
  day TEXT NOT NULL, board_id INTEGER NOT NULL, vid TEXT NOT NULL, hits INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(day, board_id, vid));
"""
# (그룹, [(게시판, 형태 list|album|label, 운영자만 작성, 메인 순서 0=안 나옴)])  label = 글이 없는 메뉴 안내 줄
SEED = [
    ('카페 안내', [('이용&가격안내', 'list', 1, 0), ('가입인사', 'list', 0, 4), ('더로웰 전체공지 ▶ 필독', 'list', 1, 1),
                ('랜덤할인 이벤트중', 'list', 1, 0), ('더로웰 할인이벤트중', 'list', 1, 0), ('신입 이벤트중', 'list', 1, 0),
                ('게릴라 이벤트중', 'list', 1, 0), ('로또 이벤트중', 'list', 1, 0), ('※ 블랙회원 공지 ※', 'list', 1, 0)]),
    ('더로웰 에스테틱', [('예약 010.7389.7271', 'label', 1, 0), ('영업 AM10:00 ~ AM06:00', 'label', 1, 0),
                   ('더로웰 출근부', 'list', 1, 0), ('더로웰 후기', 'list', 0, 3)]),
    ('더로웰 ▶ 테라피스트', [(n, 'list', 1, 0) for n in (
        '초희[야간반]', '한별[주간반]', '진선[주간반]', '채린[주간반]', '라희[주간반]', '지우[주간반]',
        '하은[중간반]', '예원[주간반]', '주은[주간반]', '수정[주간반]', '윤아[중간반]', '솔미[중간반]',
        '민주[야간반]', '수빈[야간반]', '혜린[야간반]', '새봄[야간반]', '은유[주말반]', '겨울[주말반]', '단아[야간반]', '가연[중간반]')]),
    ('최고의 혜택을 드립니다', [('더로웰 갤러리', 'album', 1, 2)]),
    ('기타', [('보관함', 'list', 1, 0)]),
]


def seed(con):
    for i, (gname, boards) in enumerate(SEED):
        gid = con.execute('INSERT INTO board_group(name, ord) VALUES(?,?)', (gname, i)).lastrowid
        for j, (name, kind, admin_only, main) in enumerate(boards):
            con.execute('INSERT INTO board(group_id,name,kind,admin_only,main_slot,ord) VALUES(?,?,?,?,?,?)',
                        (gid, name, kind, admin_only, main, j))


def init_db():
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    fresh = not con.execute('SELECT 1 FROM board_group').fetchone()
    if fresh:
        seed(con)
    # hot 칸은 예전 "인기글" 기능의 흔적(지금은 안 씀). 예전 DB와 맞추려고 칸만 둔다.
    if 'hot' not in [r[1] for r in con.execute('PRAGMA table_info(board)')]:
        con.execute('ALTER TABLE board ADD COLUMN hot INTEGER NOT NULL DEFAULT 0')
        fresh = True
    if fresh:
        con.execute("UPDATE board SET hot=1 WHERE name='더로웰 출근부'")
    # 이름이 '-' 인 그룹의 게시판은 제목 없이 메뉴 맨 위에 나온다. 한 번만: 후기 게시판을 그리로 옮긴다.
    if not con.execute("SELECT 1 FROM setting WHERE k='mig_top'").fetchone():
        gid = con.execute("INSERT INTO board_group(name, ord) VALUES('-', -1)").lastrowid
        con.execute("UPDATE board SET group_id=?, ord=0 WHERE name='더로웰 후기'", (gid,))
        con.execute("INSERT INTO setting(k,v) VALUES('mig_top','1')")
    # 한 번만: 출근부를 이름 "출근부"로 바꿔 맨 위 묶음('-')의 첫 줄로 옮긴다(그 아래가 후기).
    if not con.execute("SELECT 1 FROM setting WHERE k='mig_top2'").fetchone():
        top = con.execute("SELECT id FROM board_group WHERE name='-'").fetchone()
        if top:
            con.execute("UPDATE board SET ord=1 WHERE group_id=?", top)
            con.execute("UPDATE board SET name='출근부', group_id=?, ord=0 WHERE name='더로웰 출근부'", top)
        con.execute("INSERT INTO setting(k,v) VALUES('mig_top2','1')")
    # html=1 인 글은 편집기로 쓴 글(본문이 걸러 낸 HTML), 0 은 예전 글(글자 그대로 + 사진 따로)
    if 'html' not in [r[1] for r in con.execute('PRAGMA table_info(post)')]:
        con.execute('ALTER TABLE post ADD COLUMN html INTEGER NOT NULL DEFAULT 0')
    con.commit()
    con.close()


def secret_key():
    path = os.path.join(os.path.dirname(DB), 'secret_key')
    if not os.path.exists(path):
        with open(path, 'w') as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read()


init_db()
app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)  # nginx 뒤에서 https 주소를 제대로 만들기 위해(og:image 등)
app.config.update(
    SECRET_KEY=secret_key(),
    MAX_CONTENT_LENGTH=30 * 1024 * 1024,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=bool(os.environ.get('CAFE_HTTPS')),  # HTTPS 배포 시 CAFE_HTTPS=1
)


# ---------- DB ----------
def db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys=ON')
    return g.db


@app.teardown_appcontext
def close_db(_):
    con = g.pop('db', None)
    if con:
        con.close()


def q(sql, *a):
    return db().execute(sql, a).fetchall()


def q1(sql, *a):
    return db().execute(sql, a).fetchone()


def run(sql, *a):
    cur = db().execute(sql, a)
    db().commit()
    return cur.lastrowid


# ---------- 공통 ----------
@app.before_request
def before():
    g.user = None
    if request.endpoint == 'static':
        return
    if 'csrf' not in session:
        session['csrf'] = secrets.token_hex(16)
    if request.method == 'POST' and not secrets.compare_digest(session['csrf'], request.form.get('csrf', '')):
        abort(400)
    if 'uid' in session:
        g.user = q1("SELECT * FROM user WHERE id=? AND status!='blocked'", session['uid'])
        if not g.user:
            session.pop('uid')
    track()


BOT = re.compile(r'bot|crawl|spider|slurp|yeti|daum|scrap|preview|headless|monitor|curl|wget|python|http-client|okhttp|^$', re.I)
TODAY = "date('now','localtime')"
REAL = '(seen=1 OR uid IS NOT NULL)'   # 실사용자: 우리가 준 쿠키를 다시 들고 온 브라우저, 또는 로그인 회원


def track():
    """방문 기록(하루·방문자별 1줄). 쿠키를 돌려주지 않는 로봇은 seen=0 으로 남아 통계에서 빠진다."""
    # ponytail: 요청마다 SQLite 에 1번 쓴다. 하루 수만 건을 넘기면 메모리에 모았다가 한꺼번에 쓰도록 바꾼다.
    ep = request.endpoint or ''
    if request.method != 'GET' or not ep or ep.startswith('admin') or ep == 'manifest' \
            or BOT.search(request.headers.get('User-Agent', '')):
        return
    vid = request.cookies.get('vid', '')
    seen = bool(re.fullmatch(r'[0-9a-f]{16}', vid))
    if not seen:
        vid = g.new_vid = secrets.token_hex(8)
    g.vid = vid
    run(f'INSERT INTO visit(day,vid,uid,hits,seen) VALUES({TODAY},?,?,?,?) ON CONFLICT(day,vid) DO UPDATE SET '
        'hits=hits+excluded.hits, seen=MAX(seen,excluded.seen), uid=COALESCE(excluded.uid,uid)',
        vid, g.user['id'] if g.user else None, int(ep != 'sw'), int(seen))


def board_hit(bid):
    if g.get('vid'):
        run(f'INSERT INTO board_view(day,board_id,vid,hits) VALUES({TODAY},?,?,1) '
            'ON CONFLICT(day,board_id,vid) DO UPDATE SET hits=hits+1', bid, g.vid)


@app.after_request
def set_vid(resp):
    if g.get('new_vid'):
        resp.set_cookie('vid', g.new_vid, max_age=365 * 86400, httponly=True, samesite='Lax',
                        secure=app.config['SESSION_COOKIE_SECURE'])
    return resp


def settings():
    return {**DEFAULTS, **{r['k']: r['v'] for r in q('SELECT * FROM setting')}}


@app.template_filter('tel')
def tel(v):
    return re.sub(r'[^0-9+]', '', v or '')


@app.route('/manifest.webmanifest')
def manifest():
    # 휴대폰 홈 화면 바로가기용
    s = settings()
    icons = [{'src': url_for('static', filename=f'img/icon-{n}.png'), 'sizes': f'{n}x{n}', 'type': 'image/png'} for n in (192, 512)]
    r = jsonify(name=s['site_name'], short_name=s['site_name'][:12], start_url='/', display='standalone',
                scope='/', id='/', background_color='#ffffff', theme_color=s['color'], icons=icons)
    r.mimetype = 'application/manifest+json'
    return r


@app.template_filter('body')
def body_html(text):
    """글 본문: 전부 이스케이프하고, "| 칸 | 칸 |" 으로 시작하는 줄이 이어지면 표로 바꾼다(첫 줄은 머리글)."""
    out, rows = [], []

    def flush():
        if rows:
            cells = lambda r, tag: Markup('').join(Markup('<%s>%%s</%s>' % (tag, tag)) % c for c in r)
            out.append(Markup('<div class="scroll"><table class="btable"><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>') % (
                cells(rows[0], 'th'), Markup('').join(Markup('<tr>%s</tr>') % cells(r, 'td') for r in rows[1:])))
            rows.clear()
    for line in (text or '').splitlines():
        s = line.strip()
        if s.startswith('|') and s.count('|') >= 2:
            rows.append([c.strip() for c in s.strip('|').split('|')])
        else:
            flush()
            out.append(Markup('%s' + '\n') % line)
    flush()
    return Markup('').join(out)


# ---------- 편집기 본문 ----------
TAGS = set('p div br span b strong i em u s h2 h3 ul ol li hr blockquote table thead tbody tfoot tr td th img a'.split())
VOID = {'br', 'hr', 'img'}
CSS = {'color', 'background-color', 'text-align', 'font-weight', 'font-style', 'text-decoration', 'font-size'}
UPIMG = re.compile(r'/static/uploads/([0-9a-f]{32}\.(?:jpg|png|gif|webp))')


class Clean(HTMLParser):
    """허용한 태그·속성만 새로 써서 내보낸다(나머지 태그는 버리고 글자는 이스케이프). 열린 태그는 끝에서 모두 닫는다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.open, self.skip = [], [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.skip += 1
        if self.skip or tag not in TAGS:
            return
        a, keep = {k: v or '' for k, v in attrs}, []
        if tag == 'img':   # 우리 서버에 올린 사진만. 주소는 경로만 남긴다(복사해 온 글의 전체 주소 포함)
            m = UPIMG.search(a.get('src', '').split('?')[0])
            if not m or not a['src'].split('?')[0].endswith(m.group(0)):
                return
            keep.append(('src', m.group(0)))
        elif tag == 'a' and re.match(r'https?://', a.get('href', '')):
            keep += [('href', a['href'][:500]), ('target', '_blank'), ('rel', 'nofollow noopener')]
        elif tag in ('td', 'th'):
            keep += [(k, a[k]) for k in ('colspan', 'rowspan') if re.fullmatch(r'[0-9]{1,2}', a.get(k, ''))]
        css = []
        for d in a.get('style', '').split(';'):
            k, _, v = (x.strip().lower() for x in d.partition(':'))
            if k in CSS and re.fullmatch(r'[0-9]{1,2}(\.[0-9])?(px|pt)' if k == 'font-size' else r'[#a-z0-9 .,%()-]{1,40}', v):
                css.append(f'{k}:{v}')
        if css:
            keep.append(('style', ';'.join(css)))
        self.out.append('<%s%s>' % (tag, ''.join(' %s="%s"' % (k, escape(v, True)) for k, v in keep)))
        if tag not in VOID:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.skip = max(0, self.skip - 1)
        elif tag in self.open:
            while self.out.append('</%s>' % self.open[-1]) or self.open.pop() != tag:
                pass

    def handle_data(self, data):
        if not self.skip:
            self.out.append(escape(data, False))


def clean(html):
    c = Clean()
    c.feed(html or '')
    c.close()
    return ''.join(c.out + ['</%s>' % t for t in reversed(c.open)]).strip()


def plain(html):
    return re.sub(r'<[^>]*>', ' ', html)


def legacy_html(p, imgs):
    """예전 글(글자 + 따로 붙인 사진)을 편집기에서 고칠 수 있게 HTML 로 바꾼다. 보이던 순서 그대로: 사진 먼저, 그다음 글."""
    return clean(''.join('<img src="/static/uploads/%s"><br>' % i['file'] for i in imgs)
                 + str(body_html(p['body'])).replace('\n', '<br>'))


@app.template_global()
def table_tpl():
    """글쓰기 "출근부 양식" 버튼이 넣는 표. 테라피스트 그룹의 게시판 이름으로 줄을 채운다."""
    names = [r['name'].replace('[', '▶').replace(']', '') for r in q(
        "SELECT b.name FROM board b JOIN board_group g ON g.id=b.group_id "
        "WHERE g.name LIKE '%테라피스트%' AND b.hidden=0 ORDER BY b.ord, b.id")] or ['이름', '이름', '이름']
    head = '<tr>' + ''.join(f'<th>{h}</th>' for h in ('테라피스트', '근무시간', '출근여부', '근무요일')) + '</tr>'
    return Markup('<table><tbody>' + head + ''.join(
        f'<tr><td style="font-weight:bold">{escape(n)}</td><td>00:00-00:00</td><td>O</td><td><br></td></tr>' for n in names) + '</tbody></table><p><br></p>')


@app.route('/sw.js')
def sw():
    # 일부 브라우저(삼성 인터넷 등)는 서비스 워커가 있어야 "홈 화면에 추가" 설치 창을 띄운다. 캐시는 하지 않는다.
    return app.response_class("self.addEventListener('fetch', () => {});", mimetype='application/javascript')


@app.context_processor
def ctx():
    if request.endpoint == 'static':
        return {}
    site = settings()
    groups = [(gr, q('SELECT * FROM board WHERE group_id=? AND hidden=0 ORDER BY ord, id', gr['id']))
              for gr in q('SELECT * FROM board_group ORDER BY ord, id')]
    top = [b for gr, bs in groups if gr['name'] == '-' for b in bs]   # 제목 없이 메뉴 맨 위(전체글보기 아래)와 모바일 탭에 나오는 게시판
    groups = [x for x in groups if x[0]['name'] != '-']
    ban = {}
    recent_comments = q('SELECT c.post_id, p.title FROM comment c JOIN post p ON p.id=c.post_id '
                        'JOIN board b ON b.id=p.board_id WHERE b.hidden=0 ORDER BY c.id DESC LIMIT 5')
    for b in q('SELECT * FROM banner ORDER BY ord, id'):
        ban.setdefault(b['pos'], []).append(b)
    my = g.user and q1('SELECT (SELECT COUNT(*) FROM post WHERE user_id=?) pc, '
                       '(SELECT COUNT(*) FROM comment WHERE user_id=?) cc', g.user['id'], g.user['id'])
    return dict(
        site=site, groups=groups, top=top, ban=ban, me=g.user, my=my, recent_comments=recent_comments,
        csrf=Markup('<input type="hidden" name="csrf" value="%s">' % session.get('csrf', '')),
    )


@app.template_filter('num')
def num(n):
    return f'{n / 10000:.1f}만' if n >= 10000 else f'{n:,}'


def approved(f):
    @wraps(f)
    def w(*a, **k):
        if not g.user:
            return redirect(url_for('login', next=request.path if request.method == 'GET' else None))
        if g.user['status'] != 'approved':
            flash('가입 승인 후 이용할 수 있습니다.')
            return redirect(url_for('index'))
        return f(*a, **k)
    return w


def admin(f):
    @wraps(f)
    def w(*a, **k):
        if not g.user:
            return redirect(url_for('login', next=request.path))
        if not g.user['is_admin']:
            abort(403)
        return f(*a, **k)
    return w


MAGIC = {b'\xff\xd8\xff': 'jpg', b'\x89PNG': 'png', b'GIF8': 'gif', b'RIFF': 'webp'}


def save_image(f):
    """파일 앞부분으로 이미지인지 확인하고, 확장자·이름은 서버가 정한다."""
    if not f or not f.filename:
        return None
    head = f.read(12)
    f.seek(0)
    ext = next((e for m, e in MAGIC.items() if head.startswith(m)), None)
    if ext == 'webp' and head[8:12] != b'WEBP':
        ext = None
    if not ext:
        flash('jpg, png, gif, webp 이미지만 올릴 수 있습니다.')
        return None
    name = uuid.uuid4().hex + '.' + ext
    f.save(os.path.join(UPLOAD, name))
    return name


def remove_file(name):
    if q1('SELECT 1 FROM post_image WHERE file=?', name):   # 다른 글이 같은 사진을 쓰고 있으면(글을 복사해 쓴 경우) 남긴다
        return
    try:
        os.remove(os.path.join(UPLOAD, name))
    except OSError:
        pass


POST_SQL = """SELECT p.*, u.nick, b.name bname, b.admin_only,
  (SELECT file FROM post_image WHERE post_id=p.id ORDER BY id LIMIT 1) thumb,
  (SELECT COUNT(*) FROM comment WHERE post_id=p.id) cc,
  p.created > datetime('now','localtime','-1 day') fresh
  FROM post p JOIN user u ON u.id=p.user_id JOIN board b ON b.id=p.board_id """


def posts(where='1', args=(), order='p.notice DESC, p.id DESC', limit=PER, offset=0):  # 공지는 항상 맨 위
    # where/order 는 코드 안의 고정 문자열만 넘긴다 (사용자 입력은 args 로).
    return q(POST_SQL + f'WHERE b.hidden=0 AND ({where}) ORDER BY {order} LIMIT ? OFFSET ?', *args, limit, offset)


def listing(title, where='1', args=(), order='p.notice DESC, p.id DESC', **extra):
    page = max(1, request.args.get('page', 1, type=int))
    rows = posts(where, args, order, PER + 1, (page - 1) * PER)
    return render_template('list.html', title=title, rows=rows[:PER], more=len(rows) > PER, page=page, **extra)


# ---------- 보기 ----------
@app.route('/')
def index():
    # 목록형 위젯은 전체공지를 맨 위에 붙인다. 앨범형은 그 게시판 사진 6장.
    widgets = [(b, posts('p.board_id=?', (b['id'],), limit=6) if b['kind'] == 'album' else
                posts('p.board_id=? OR p.notice=1', (b['id'],), 'p.notice DESC, p.id DESC', 13))
               for b in q("SELECT * FROM board WHERE hidden=0 AND main_slot>0 AND kind!='label' ORDER BY main_slot, id")]
    return render_template('index.html', recent=posts(limit=14), widgets=widgets)


@app.route('/my')
@approved
def my_posts():
    return listing('내가 쓴 글', 'p.user_id=?', (g.user['id'],), show_board=True)


@app.route('/all')
def all_posts():
    return listing('전체글보기', show_board=True)


@app.route('/notices')
def notices():
    return listing('전체공지', 'p.notice=1', show_board=True)


@app.route('/search')
def search():
    kw = request.args.get('q', '').strip()[:50]
    like = '%' + kw + '%'
    if not kw:
        return render_template('list.html', title='검색', rows=[], more=False, page=1, kw='')
    if g.user and g.user['status'] == 'approved':
        return listing(f'검색: {kw}', 'p.title LIKE ? OR p.body LIKE ?', (like, like), show_board=True, kw=kw)
    return listing(f'검색: {kw}', 'p.title LIKE ?', (like,), show_board=True, kw=kw)  # 미승인은 제목만


@app.route('/b/<int:bid>')
def board(bid):
    b = q1("SELECT * FROM board WHERE id=? AND hidden=0 AND kind!='label'", bid) or abort(404)
    board_hit(bid)
    where = 'p.board_id=?' if b['kind'] == 'album' else 'p.board_id=? OR p.notice=1'  # 공지는 모든 목록 맨 위
    return listing(b['name'], where, (bid,), 'p.notice DESC, p.id DESC', board=b)


@app.route('/p/<int:pid>')
@approved
def post(pid):
    p = q1(POST_SQL + 'WHERE p.id=? AND (b.hidden=0 OR ?)', pid, g.user['is_admin']) or abort(404)
    run('UPDATE post SET views=views+1 WHERE id=?', pid)
    board_hit(p['board_id'])
    return render_template(
        'post.html', p=p,
        imgs=q('SELECT * FROM post_image WHERE post_id=? ORDER BY id', pid),
        comments=q('SELECT c.*, u.nick FROM comment c JOIN user u ON u.id=c.user_id WHERE c.post_id=? ORDER BY c.id', pid))


# ---------- 글쓰기 ----------
def writable_boards():
    sql = "SELECT b.*, gr.name gname FROM board b JOIN board_group gr ON gr.id=b.group_id WHERE b.hidden=0 AND b.kind!='label'"
    if not g.user['is_admin']:
        sql += ' AND b.admin_only=0'
    return q(sql + ' ORDER BY gr.ord, gr.id, b.ord, b.id')


def sync_images(pid, body):
    """본문에 들어 있는 사진을 post_image 에 맞춘다(목록의 사진 표시·앨범 썸네일용). 본문에서 뺀 사진은 파일도 지운다."""
    files = [f for f in dict.fromkeys(UPIMG.findall(body)) if os.path.exists(os.path.join(UPLOAD, f))]
    have = [r['file'] for r in q('SELECT file FROM post_image WHERE post_id=? ORDER BY id', pid)]
    if have != files:
        run('DELETE FROM post_image WHERE post_id=?', pid)
        for f in files:
            run('INSERT INTO post_image(post_id, file) VALUES(?,?)', pid, f)
        for f in set(have) - set(files):
            remove_file(f)


@app.post('/upload')
@approved
def upload():
    # ponytail: 올려 놓고 글을 등록하지 않으면 파일이 남는다. 용량이 문제 되면 post_image 에 없는 오래된 파일을 지우는 정리를 붙인다.
    return uploaded(request.files.get('image'))


def uploaded(f):
    name = save_image(f)
    session.pop('_flashes', None)
    if not name:
        return jsonify(error='jpg, png, gif, webp 이미지만 올릴 수 있습니다.'), 400
    return jsonify(url=url_for('static', filename='uploads/' + name))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


@app.post('/fetch')
@approved
def fetch_image():
    """네이버 카페 글을 복사해 붙일 때 그 안의 사진을 우리 서버로 가져온다. 네이버 사진 서버(pstatic.net) 주소만 받는다."""
    url = request.form.get('src', '')
    if not re.match(r'https://[a-z0-9.-]+\.pstatic\.net/', url):
        return jsonify(error='가져올 수 없는 주소입니다.'), 400
    try:
        req = urllib.request.Request(urllib.parse.quote(url, safe=":/?&=%~._-+,;@!*'()"),
                                     headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://cafe.naver.com/'})
        with urllib.request.build_opener(NoRedirect).open(req, timeout=10) as r:
            data = r.read(30 * 1024 * 1024)
    except Exception:
        return jsonify(error='사진을 가져오지 못했습니다.'), 400
    return uploaded(FileStorage(io.BytesIO(data), filename='x'))


def banned_in(*texts):
    """금칙어가 들어 있으면 그 단어를 돌려준다. 띄어쓰기·대소문자는 무시하고, 운영자 글은 검사하지 않는다."""
    if g.user['is_admin']:
        return None
    text = re.sub(r'\s+', '', ' '.join(texts)).lower()
    for w in re.split(r'[,\n]', settings()['banned']):
        w = re.sub(r'\s+', '', w).lower()
        if w and w in text:
            return w
    return None


def post_fields():
    """(제목, 내용, 공지 여부, 오류 문구). 오류가 있으면 저장하지 않는다."""
    f = request.form
    notice = 1 if g.user['is_admin'] and f.get('notice') else 0
    title, body = f.get('title', '').strip()[:100], clean(f.get('body', ''))
    bad = banned_in(title, plain(body))
    err = f'금칙어가 들어 있어 등록할 수 없습니다: {bad}' if bad else '내용이 너무 깁니다.' if len(body) > 300000 \
        else None if title else '제목을 입력하세요.'
    return title, body, notice, err


@app.route('/write', methods=['GET', 'POST'])
@approved
def write():
    boards = writable_boards()
    if request.method == 'POST':
        bid = request.form.get('board_id', type=int)
        if bid not in [b['id'] for b in boards]:
            abort(403)
        title, body, notice, err = post_fields()
        if not err:
            pid = run('INSERT INTO post(board_id,user_id,title,body,notice,html) VALUES(?,?,?,?,?,1)',
                      bid, g.user['id'], title, body, notice)
            sync_images(pid, body)
            return redirect(url_for('post', pid=pid))
        flash(err)
    sel = request.values.get('board_id', type=int) or request.args.get('board', type=int)
    return render_template('form.html', boards=boards, sel=sel, p=request.form, ed=clean(request.form.get('body')))


def own_post(pid):
    p = q1('SELECT * FROM post WHERE id=?', pid) or abort(404)
    if p['user_id'] != g.user['id'] and not g.user['is_admin']:
        abort(403)
    return p


@app.route('/p/<int:pid>/edit', methods=['GET', 'POST'])
@approved
def edit(pid):
    p = own_post(pid)
    if request.method == 'POST':
        title, body, notice, err = post_fields()
        if not err:
            run('UPDATE post SET title=?, body=?, notice=?, html=1 WHERE id=?', title, body, notice, pid)
            sync_images(pid, body)
            return redirect(url_for('post', pid=pid))
        flash(err)
        p = {**p, 'title': title, 'body': body, 'html': 1}   # 쓰던 내용은 그대로 다시 보여 준다
    ed = p['body'] if p['html'] else legacy_html(p, q('SELECT * FROM post_image WHERE post_id=? ORDER BY id', pid))
    return render_template('form.html', boards=None, p=p, ed=ed)


@app.post('/p/<int:pid>/delete')
@approved
def delete(pid):
    p = own_post(pid)
    files = q('SELECT file FROM post_image WHERE post_id=?', pid)
    run('DELETE FROM post WHERE id=?', pid)  # 사진·댓글은 CASCADE
    for img in files:
        remove_file(img['file'])
    if request.form.get('back') == 'admin':
        return redirect(url_for('admin_posts'))
    return redirect(url_for('board', bid=p['board_id']))


@app.post('/p/<int:pid>/comment')
@approved
def comment(pid):
    q1('SELECT 1 FROM post WHERE id=?', pid) or abort(404)
    body = request.form.get('body', '').strip()[:1000]
    bad = banned_in(body)
    if bad:
        flash(f'금칙어가 들어 있어 등록할 수 없습니다: {bad}')
    elif body:
        run('INSERT INTO comment(post_id,user_id,body) VALUES(?,?,?)', pid, g.user['id'], body)
    return redirect(url_for('post', pid=pid) + '#comments')


@app.post('/c/<int:cid>/delete')
@approved
def comment_delete(cid):
    c = q1('SELECT * FROM comment WHERE id=?', cid) or abort(404)
    if c['user_id'] != g.user['id'] and not g.user['is_admin']:
        abort(403)
    run('DELETE FROM comment WHERE id=?', cid)
    return redirect(url_for('post', pid=c['post_id']) + '#comments')


# ---------- 회원 ----------
# ponytail: 메모리 보관·아이디 기준 제한(프록시 뒤에서도 동작). 워커를 여러 개 띄우면 DB로 옮긴다.
FAILS = {}


@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        f = request.form
        name, pw, nick = f.get('username', '').strip().lower(), f.get('pw', ''), f.get('nick', '').strip()
        if not re.fullmatch(r'[a-z0-9_]{4,20}', name):
            flash('아이디는 영문 소문자·숫자 4~20자입니다.')
        elif len(pw) < 8:
            flash('비밀번호는 8자 이상입니다.')
        elif pw != f.get('pw2', ''):
            flash('비밀번호 확인이 일치하지 않습니다.')
        elif not 2 <= len(nick) <= 12:
            flash('닉네임은 2~12자입니다.')
        else:
            try:
                uid = run('INSERT INTO user(username, pw, nick) VALUES(?,?,?)', name, generate_password_hash(pw), nick)
            except sqlite3.IntegrityError:
                flash('이미 사용 중인 아이디 또는 닉네임입니다.')
            else:
                session.clear()
                session['uid'] = uid
                flash('가입 신청이 접수되었습니다. 운영자 승인 후 글 보기와 글쓰기가 가능합니다.')
                return redirect(url_for('index'))
    return render_template('auth.html', mode='signup')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        name = request.form.get('username', '').strip().lower()
        now = time.time()
        fails = [t for t in FAILS.get(name, []) if now - t < 600]
        u = q1('SELECT * FROM user WHERE username=?', name)
        if len(fails) >= 5:
            flash('로그인 시도가 너무 많습니다. 10분 뒤 다시 시도하세요.')
        elif not u or not check_password_hash(u['pw'], request.form.get('pw', '')):
            if len(FAILS) > 10000:
                FAILS.clear()
            FAILS[name] = fails + [now]
            flash('아이디 또는 비밀번호가 맞지 않습니다.')
        elif u['status'] == 'blocked':
            flash('이용이 제한된 계정입니다.')
        else:
            session.clear()
            session['uid'] = u['id']
            nxt = request.form.get('next', '')
            ok = nxt.startswith('/') and not nxt.startswith('//') and '\\' not in nxt
            return redirect(nxt if ok else url_for('index'))
    return render_template('auth.html', mode='login')


@app.post('/logout')
def logout():
    session.clear()
    return redirect(url_for('index'))


# ---------- 관리자 ----------
@app.route('/admin/')
@admin
def admin_members():
    users = q("SELECT u.*, (SELECT COUNT(*) FROM post WHERE user_id=u.id) pc FROM user u "
              "ORDER BY u.status='pending' DESC, u.id DESC")
    return render_template('admin.html', tab='members', users=users)


@app.post('/admin/user/<int:uid>/<act>')
@admin
def admin_user(uid, act):
    u = q1('SELECT * FROM user WHERE id=?', uid) or abort(404)
    if u['is_admin']:
        abort(403)
    if act == 'approve':
        run("UPDATE user SET status='approved' WHERE id=?", uid)
    elif act == 'block':
        run("UPDATE user SET status='blocked' WHERE id=?", uid)
    elif act == 'delete':
        if q1('SELECT 1 FROM post WHERE user_id=? UNION SELECT 1 FROM comment WHERE user_id=?', uid, uid):
            flash('글이나 댓글이 있는 회원은 삭제 대신 정지하세요.')
        else:
            run('DELETE FROM user WHERE id=?', uid)
    else:
        abort(404)
    return redirect(url_for('admin_members'))


@app.route('/admin/user/<int:uid>', methods=['GET', 'POST'])
@admin
def admin_user_edit(uid):
    """회원 정보 보기 + 수정(닉네임·비밀번호 재설정·상태)."""
    u = q1('SELECT * FROM user WHERE id=?', uid) or abort(404)
    if request.method == 'POST':
        f = request.form
        nick, pw, status = f.get('nick', '').strip(), f.get('pw', ''), f.get('status')
        if not 2 <= len(nick) <= 12:
            flash('닉네임은 2~12자입니다.')
        elif pw and len(pw) < 8:
            flash('비밀번호는 8자 이상입니다.')
        elif q1('SELECT 1 FROM user WHERE nick=? AND id!=?', nick, uid):
            flash('이미 사용 중인 닉네임입니다.')
        else:
            run('UPDATE user SET nick=? WHERE id=?', nick, uid)
            if pw:
                run('UPDATE user SET pw=? WHERE id=?', generate_password_hash(pw), uid)
            if not u['is_admin'] and status in ('pending', 'approved', 'blocked'):  # 운영자 상태는 못 바꿈
                run('UPDATE user SET status=? WHERE id=?', status, uid)
            flash('저장했습니다.')
        return redirect(url_for('admin_user_edit', uid=uid))
    return render_template(
        'admin.html', tab='user', u=u,
        pc=q1('SELECT COUNT(*) n FROM post WHERE user_id=?', uid)['n'],
        cc=q1('SELECT COUNT(*) n FROM comment WHERE user_id=?', uid)['n'],
        rows=posts('p.user_id=?', (uid,), 'p.id DESC', 10))


@app.route('/admin/stats')
@admin
def admin_stats():
    run(f"DELETE FROM visit WHERE day<date('now','localtime','-90 day')")
    run(f"DELETE FROM board_view WHERE day<date('now','localtime','-90 day')")

    def uniq(n):   # 최근 n일 동안의 실사용자 수(같은 사람은 1명)
        return q1(f"SELECT COUNT(DISTINCT vid) c FROM visit WHERE {REAL} AND day>date('now','localtime',?)", f'-{n} day')['c']
    days = q(f"""SELECT day, COUNT(*) v, COUNT(uid) m, SUM(hits) pv,
                 (SELECT COUNT(*) FROM user WHERE substr(created,1,10)=visit.day) su,
                 (SELECT COUNT(*) FROM post WHERE substr(created,1,10)=visit.day) po,
                 (SELECT COUNT(*) FROM comment WHERE substr(created,1,10)=visit.day) co
                 FROM visit WHERE {REAL} AND day>date('now','localtime','-14 day') GROUP BY day ORDER BY day DESC""")
    boards = q(f"""SELECT b.name, (SELECT COUNT(*) FROM post WHERE board_id=b.id) posts,
                   COUNT(DISTINCT CASE WHEN x.day={TODAY} THEN x.vid END) d1,
                   COUNT(DISTINCT CASE WHEN x.day>date('now','localtime','-7 day') THEN x.vid END) d7,
                   COUNT(DISTINCT x.vid) d30, COALESCE(SUM(x.hits), 0) pv
                   FROM board b LEFT JOIN (
                     SELECT bv.* FROM board_view bv JOIN visit v ON v.day=bv.day AND v.vid=bv.vid
                     WHERE (v.seen=1 OR v.uid IS NOT NULL) AND bv.day>date('now','localtime','-30 day')) x ON x.board_id=b.id
                   WHERE b.kind!='label' GROUP BY b.id ORDER BY d30 DESC, pv DESC, b.id""")
    return render_template(
        'admin.html', tab='stats', days=days, boards=boards, peak=max([d['v'] for d in days] or [1]),
        tot=dict(d1=uniq(1), d7=uniq(7), d30=uniq(30),
                 users=q1("SELECT COUNT(*) c FROM user WHERE status='approved'")['c'],
                 wait=q1("SELECT COUNT(*) c FROM user WHERE status='pending'")['c'],
                 posts=q1('SELECT COUNT(*) c FROM post')['c']))


@app.route('/admin/posts')
@admin
def admin_posts():
    page = max(1, request.args.get('page', 1, type=int))
    rows = q(POST_SQL + 'ORDER BY p.id DESC LIMIT ? OFFSET ?', PER + 1, (page - 1) * PER)
    return render_template('admin.html', tab='posts', rows=rows[:PER], more=len(rows) > PER, page=page)


@app.post('/admin/post/<int:pid>/notice')
@admin
def admin_notice(pid):
    run('UPDATE post SET notice=1-notice WHERE id=?', pid)
    return redirect(url_for('admin_posts', page=request.form.get('page', type=int)))


@app.route('/admin/boards', methods=['GET', 'POST'])
@admin
def admin_boards():
    if request.method == 'POST':
        f = request.form
        act, i, name, ordv = f.get('act'), f.get('id', type=int), f.get('name', '').strip()[:30], f.get('ord', 0, type=int)
        gid = f.get('group_id', type=int)
        kind = f.get('kind') if f.get('kind') in ('list', 'album', 'label') else 'list'
        ms = f.get('main_slot', '')  # 메인 순서: 숫자, 0이면 메인에 안 나옴
        flags = [1 if f.get(k) else 0 for k in ('admin_only', 'hidden')] + [int(ms) if ms.isdigit() else 1 if ms else 0]
        if act == 'group_add' and name:
            run('INSERT INTO board_group(name, ord) VALUES(?,?)', name, ordv)
        elif act == 'group_save' and name:
            run('UPDATE board_group SET name=?, ord=? WHERE id=?', name, ordv, i)
        elif act == 'group_del':
            if q1('SELECT 1 FROM board WHERE group_id=?', i):
                flash('게시판이 있는 그룹은 삭제할 수 없습니다.')
            else:
                run('DELETE FROM board_group WHERE id=?', i)
        elif act in ('board_add', 'board_save') and name and q1('SELECT 1 FROM board_group WHERE id=?', gid):
            if act == 'board_add':
                run('INSERT INTO board(group_id,name,kind,ord,admin_only,hidden,main_slot) VALUES(?,?,?,?,?,?,?)',
                    gid, name, kind, ordv, *flags)
            else:
                run('UPDATE board SET group_id=?,name=?,kind=?,ord=?,admin_only=?,hidden=?,main_slot=? WHERE id=?',
                    gid, name, kind, ordv, *flags, i)
        elif act == 'board_del':
            if q1('SELECT 1 FROM post WHERE board_id=?', i):
                flash('글이 있는 게시판은 삭제할 수 없습니다. 숨김을 사용하세요.')
            else:
                run('DELETE FROM board WHERE id=?', i)
        else:
            flash('입력값을 확인하세요.')
        return redirect(url_for('admin_boards'))
    all_groups = [(gr, q('SELECT * FROM board WHERE group_id=? ORDER BY ord, id', gr['id']))
                  for gr in q('SELECT * FROM board_group ORDER BY ord, id')]
    return render_template('admin.html', tab='boards', all_groups=all_groups)


@app.route('/admin/banners', methods=['GET', 'POST'])
@admin
def admin_banners():
    if request.method == 'POST':
        f = request.form
        if f.get('act') == 'del':
            b = q1('SELECT * FROM banner WHERE id=?', f.get('id', type=int))
            if b:
                remove_file(b['image'])
                run('DELETE FROM banner WHERE id=?', b['id'])
        elif f.get('pos') in POS:
            name = save_image(request.files.get('image'))
            link = f.get('link', '').strip()[:300]
            if not link.startswith(('http://', 'https://', '/')):
                link = ''
            if name:
                run('INSERT INTO banner(pos,image,link,ord) VALUES(?,?,?,?)', f['pos'], name, link, f.get('ord', 0, type=int))
        return redirect(url_for('admin_banners'))
    return render_template('admin.html', tab='banners', banners=q('SELECT * FROM banner ORDER BY pos, ord, id'), POS=POS)


@app.route('/admin/settings', methods=['GET', 'POST'])
@admin
def admin_settings():
    if request.method == 'POST':
        for k in DEFAULTS:
            v = request.form.get(k, '').strip()[:3000 if k == 'banned' else 500]
            if k == 'color' and not re.fullmatch(r'#[0-9a-fA-F]{6}', v):
                v = DEFAULTS['color']
            run('INSERT INTO setting(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v', k, v)
        flash('저장했습니다.')
        return redirect(url_for('admin_settings'))
    return render_template('admin.html', tab='settings')


if __name__ == '__main__':
    if sys.argv[1:2] == ['admin'] and len(sys.argv) in (3, 4):
        import getpass
        pw = sys.argv[3] if len(sys.argv) == 4 else getpass.getpass('비밀번호: ')
        if len(pw) < 8:
            sys.exit('비밀번호는 8자 이상이어야 합니다.')
        con = sqlite3.connect(DB)
        nick = '운영자' if not con.execute("SELECT 1 FROM user WHERE nick='운영자'").fetchone() else '운영자_' + sys.argv[2]
        con.execute("INSERT INTO user(username,pw,nick,status,is_admin) VALUES(?,?,?,'approved',1) "
                    "ON CONFLICT(username) DO UPDATE SET pw=excluded.pw, status='approved', is_admin=1",
                    (sys.argv[2].lower(), generate_password_hash(pw), nick))
        con.commit()
        print('관리자 계정 준비 완료:', sys.argv[2].lower())
    else:
        app.run(port=int(os.environ.get('PORT', 5050)))
