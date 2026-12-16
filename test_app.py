"""권한 흐름 점검: python test_app.py"""
import os
import tempfile

os.environ['CAFE_DB'] = os.path.join(tempfile.mkdtemp(), 't.db')
import app as m  # noqa: E402


def send(c, url, **data):
    c.get('/login')
    with c.session_transaction() as s:
        data['csrf'] = s['csrf']
    return c.post(url, data=data)


def admin_features(adm):
    """관리자 탭 5개의 모든 동작을 실제로 실행한다."""
    import io
    png = b'\x89PNG\r\n\x1a\n' + b'0' * 50
    def row(sql, *a):
        with m.app.app_context():
            return m.q1(sql, *a)

    # --- 회원: 승인 → 차단 → 재승인, 삭제(글 있으면 거부, 없으면 삭제), 운영자 보호
    assert send(adm, '/admin/user/2/approve').status_code == 302
    assert row('SELECT status FROM user WHERE id=2')['status'] == 'approved'
    send(adm, '/admin/user/2/delete')                       # 글·댓글이 있는 회원
    assert row('SELECT 1 FROM user WHERE id=2'), '글 있는 회원이 삭제됨'
    c = m.app.test_client()
    send(c, '/signup', username='temp1', pw='temppass1', pw2='temppass1', nick='임시')
    uid = row("SELECT id FROM user WHERE username='temp1'")['id']
    assert '임시' in adm.get('/admin/').get_data(as_text=True)
    send(adm, f'/admin/user/{uid}/delete')
    assert not row('SELECT 1 FROM user WHERE id=?', uid)
    assert send(adm, '/admin/user/1/block').status_code == 403   # 운영자는 못 건드림
    assert send(adm, '/admin/user/2/nope').status_code == 404
    # 회원 정보 보기·수정: 닉네임, 비밀번호 재설정, 정지/해제, 중복 닉네임 거부, 운영자 상태 보호
    assert '가입인사' in adm.get('/admin/user/2').get_data(as_text=True)
    send(adm, '/admin/user/2', nick='바꾼닉', pw='newpass123', status='blocked')
    u = row('SELECT * FROM user WHERE id=2')
    assert (u['nick'], u['status']) == ('바꾼닉', 'blocked') and m.check_password_hash(u['pw'], 'newpass123')
    send(adm, '/admin/user/2', nick=row('SELECT nick FROM user WHERE id=1')['nick'], status='approved')
    assert row('SELECT nick, status FROM user WHERE id=2')['status'] == 'blocked', '중복 닉네임인데 저장됨'
    send(adm, '/admin/user/2', nick='바꾼닉', pw='short', status='approved')
    assert row('SELECT status FROM user WHERE id=2')['status'] == 'blocked', '짧은 비밀번호인데 저장됨'
    send(adm, '/admin/user/2', nick='회원1', status='approved')
    assert row('SELECT status FROM user WHERE id=2')['status'] == 'approved'
    send(adm, '/admin/user/1', nick='운영자', status='blocked')
    u = row('SELECT * FROM user WHERE id=1')
    assert (u['nick'], u['status'], u['is_admin']) == ('운영자', 'approved', 1)
    assert m.app.test_client().get('/admin/user/2').status_code in (302, 403)

    # --- 글: 공지 지정/해제, 수정(사진 추가·삭제), 관리자 탭에서 삭제
    pid = row("SELECT id FROM post WHERE title='가입인사'")['id']
    send(adm, f'/admin/post/{pid}/notice')
    assert row('SELECT notice FROM post WHERE id=?', pid)['notice'] == 1
    assert '가입인사' in adm.get('/notices').get_data(as_text=True)
    send(adm, f'/admin/post/{pid}/notice')
    assert row('SELECT notice FROM post WHERE id=?', pid)['notice'] == 0
    assert send(adm, '/upload', image=(io.BytesIO(b'<?php x'), 'a.png')).status_code == 400
    assert send(adm, '/fetch', src='https://evil.kr/a.pstatic.net/x.png').status_code == 400
    url = send(adm, '/upload', image=(io.BytesIO(png), 'a.png')).get_json()['url']
    # 본문 안의 사진(복사해 온 글처럼 전체 주소여도 됨) → post_image 에 기록, 글·표·사진 순서는 쓴 그대로
    send(adm, f'/p/{pid}/edit', title='가입인사(수정)', body=f'위<table><tr><td>칸</td></tr></table><img src="https://x.kr{url}">아래')
    img = row('SELECT * FROM post_image WHERE post_id=?', pid)
    assert img and url.endswith(img['file']) and os.path.exists(os.path.join(m.UPLOAD, img['file']))
    assert row('SELECT title FROM post WHERE id=?', pid)['title'] == '가입인사(수정)'
    h = adm.get(f'/p/{pid}').get_data(as_text=True)
    assert f'위<table><tr><td>칸</td></tr></table><img src="{url}">아래' in h
    # 같은 사진을 쓰는 글(어제 글을 복사해 쓴 경우)이 있으면 한쪽에서 빼도 파일은 남는다
    send(adm, '/write', board_id=2, title='복사글', body=f'<img src="{url}">')
    cp = row("SELECT id FROM post WHERE title='복사글'")['id']
    send(adm, f'/p/{pid}/edit', title='가입인사(수정)', body='b')
    assert not row('SELECT 1 FROM post_image WHERE post_id=?', pid)
    assert os.path.exists(os.path.join(m.UPLOAD, img['file']))
    send(adm, f'/p/{cp}/delete')
    assert not os.path.exists(os.path.join(m.UPLOAD, img['file']))
    assert '가입인사(수정)' in adm.get('/admin/posts').get_data(as_text=True)
    r = send(adm, f'/p/{pid}/delete', back='admin')
    assert r.headers['Location'].endswith('/admin/posts') and not row('SELECT 1 FROM post WHERE id=?', pid)

    # --- 게시판: 그룹 추가/저장/삭제, 게시판 추가/저장(형태·옵션·순서)/삭제, 삭제 거부 조건
    send(adm, '/admin/boards', act='group_add', name='테스트그룹', ord=50)
    gid = row("SELECT id FROM board_group WHERE name='테스트그룹'")['id']
    send(adm, '/admin/boards', act='group_save', id=gid, name='테스트그룹2', ord=51)
    assert row('SELECT name, ord FROM board_group WHERE id=?', gid)['name'] == '테스트그룹2'
    send(adm, '/admin/boards', act='board_add', group_id=gid, name='새게시판', kind='album', admin_only='on')
    b = row("SELECT * FROM board WHERE name='새게시판'")
    assert b['kind'] == 'album' and b['admin_only'] == 1 and b['main_slot'] == 0
    assert '새게시판' in adm.get('/').get_data(as_text=True)            # 사이드 메뉴에 나옴
    send(adm, '/admin/boards', act='board_save', id=b['id'], group_id=gid, name='새게시판2', kind='list', ord=3, main_slot='on')
    b2 = row('SELECT * FROM board WHERE id=?', b['id'])
    assert (b2['name'], b2['kind'], b2['admin_only'], b2['main_slot'], b2['ord']) == ('새게시판2', 'list', 0, 1, 3)
    send(adm, '/admin/boards', act='board_save', id=b['id'], group_id=gid, name='새게시판2', kind='list', hidden='on')
    assert adm.get(f"/b/{b['id']}").status_code == 404                  # 숨김이면 안 열림
    assert '새게시판2' in adm.get('/admin/boards').get_data(as_text=True)  # 관리자에는 보임
    send(adm, '/admin/boards', act='group_del', id=gid)                 # 게시판 있는 그룹
    assert row('SELECT 1 FROM board_group WHERE id=?', gid)
    send(adm, '/admin/boards', act='board_del', id=1)                   # 글 있는 게시판
    assert row('SELECT 1 FROM board WHERE id=1')
    send(adm, '/admin/boards', act='board_del', id=b['id'])
    send(adm, '/admin/boards', act='group_del', id=gid)
    assert not row('SELECT 1 FROM board WHERE id=?', b['id']) and not row('SELECT 1 FROM board_group WHERE id=?', gid)

    # --- 배너: 위치 5종 올리기 → 화면 반영 → 삭제(파일도), 가짜 이미지·이상한 링크 거부
    for pos in m.POS:
        send(adm, '/admin/banners', pos=pos, link='https://example.com/x', ord=1, image=(io.BytesIO(png), 'x.png'))
    bans = {}
    with m.app.app_context():
        for r in m.q('SELECT * FROM banner'):
            bans[r['pos']] = r
    assert set(bans) == set(m.POS)
    home = adm.get('/').get_data(as_text=True)
    for pos, r in bans.items():
        assert r['image'] in home, pos + ' 배너가 메인에 안 나옴'
    assert 'https://example.com/x' in home
    n = row('SELECT COUNT(*) c FROM banner')['c']
    send(adm, '/admin/banners', pos='best', image=(io.BytesIO(b'<?php x'), 'x.png'))
    assert row('SELECT COUNT(*) c FROM banner')['c'] == n
    send(adm, '/admin/banners', pos='best', link='javascript:alert(1)', image=(io.BytesIO(png), 'x.png'))
    assert row('SELECT link FROM banner ORDER BY id DESC')['link'] == ''
    with m.app.app_context():
        allb = m.q('SELECT * FROM banner')
    for r in allb:
        send(adm, '/admin/banners', act='del', id=r['id'])
        assert not os.path.exists(os.path.join(m.UPLOAD, r['image']))
    assert row('SELECT COUNT(*) c FROM banner')['c'] == 0

    # --- 사이트 설정: 전 항목 저장 → 화면 반영, 잘못된 색은 기본값
    vals = dict(site_name='테스트 스파', tagline='한줄소개X', intro='소개글X', best_title='추천X',
                color='#112233', cover_phone='010-0000-0000', banned='금칙X')
    assert set(vals) == set(m.DEFAULTS), '설정 항목이 테스트와 다름'
    send(adm, '/admin/settings', **vals)
    home = adm.get('/').get_data(as_text=True)
    for k, v in vals.items():
        if k not in ('best_title', 'banned', 'cover_phone'):                              # 추천 제목은 추천 배너가 있을 때만 표시
            assert v in home, k + ' 가 메인에 반영 안 됨'
    form = adm.get('/admin/settings').get_data(as_text=True)
    assert all(v in form for v in vals.values())
    send(adm, '/admin/settings', **{**vals, 'color': 'red;}'})
    assert row("SELECT v FROM setting WHERE k='color'")['v'] == m.DEFAULTS['color']


def main():
    with m.app.app_context():
        m.run("INSERT INTO user(username,pw,nick,status,is_admin) VALUES('boss',?,'운영자','approved',1)",
              m.generate_password_hash('bosspass1'))
    adm, mem, anon = m.app.test_client(), m.app.test_client(), m.app.test_client()

    # 화면이 깨지지 않는지
    for url in ('/', '/all', '/notices', '/search?q=a', '/b/1', '/login', '/signup'):
        assert anon.get(url).status_code == 200, url
    # CSRF 토큰 없는 POST 거부
    assert anon.post('/login', data={'username': 'boss', 'pw': 'bosspass1'}).status_code == 400

    assert send(adm, '/login', username='boss', pw='bosspass1').status_code == 302
    bad = ('<script>alert(1)</script><b onclick="x()" style="color:#f00;position:fixed;background:url(x)">굵게</b>'
           '<img src="http://evil.kr/a.png" onerror="x()"><a href="javascript:x()">링크</a><iframe src="x"></iframe><div>안 닫음')
    assert send(adm, '/write', board_id=1, title='공지 글', body=bad, notice='1').status_code == 302
    for url in ('/admin/', '/admin/posts', '/admin/boards', '/admin/banners', '/admin/settings', '/p/1/edit', '/write'):
        assert adm.get(url).status_code == 200, url
    html = adm.get('/p/1').get_data(as_text=True)
    # 본문은 허용한 태그·속성만 남는다
    assert '<b style="color:#f00">굵게</b><a>링크</a><div>안 닫음</div>' in html
    html = html[html.index('class="txt rich">'):html.index('</article>')]
    assert not any(x in html for x in ('alert(1)', 'onclick', 'onerror', 'evil.kr', 'javascript:', '<iframe', 'position'))

    # 비회원: 목록은 보이고 본문은 로그인으로
    assert '공지 글' in anon.get('/b/1').get_data(as_text=True)
    assert '/login' in anon.get('/p/1').headers['Location']

    # 가입 → 승인 대기: 본문·글쓰기 불가
    assert send(mem, '/signup', username='user1', pw='userpass1', pw2='userpass1', nick='회원1').status_code == 302
    assert mem.get('/p/1').headers['Location'] == '/'
    assert mem.get('/write').headers['Location'] == '/'
    assert send(mem, '/p/1/comment', body='x').headers['Location'] == '/'
    assert mem.get('/admin/').status_code == 403

    # 승인 후: 본문·댓글·글쓰기 가능, 운영자 전용 게시판·남의 글은 불가
    assert send(adm, '/admin/user/2/approve').status_code == 302
    assert mem.get('/p/1').status_code == 200
    assert send(mem, '/p/1/comment', body='좋아요').status_code == 302
    assert send(mem, '/write', board_id=1, title='x').status_code == 403
    assert send(mem, '/write', board_id=2, title='가입인사', body='안녕하세요').status_code == 302
    assert send(mem, '/p/1/delete').status_code == 403
    assert mem.get('/p/2/edit').status_code == 200
    assert '좋아요' in mem.get('/p/1').get_data(as_text=True)

    # 차단하면 즉시 로그아웃 상태
    assert send(adm, '/admin/user/2/block').status_code == 302
    assert '/login' in mem.get('/p/1').headers['Location']
    admin_features(adm)
    # 금칙어: 제목·내용·댓글 차단(띄어쓰기·대소문자 무시), 쓰던 내용 유지, 운영자는 통과
    def row(sql, *a):
        with m.app.app_context():
            return m.q1(sql, *a)
    with m.app.app_context():
        m.run("INSERT INTO setting(k,v) VALUES('banned','나쁜말, SPAM\n') ON CONFLICT(k) DO UPDATE SET v=excluded.v")
        m.run("UPDATE user SET status='approved' WHERE id=2")
        n0 = m.q1('SELECT COUNT(*) n FROM post')['n']
        c0 = m.q1('SELECT COUNT(*) n FROM comment')['n']
        mine = m.run("INSERT INTO post(board_id,user_id,title,body) VALUES(2,2,'내글','원래내용')")
    assert send(mem, '/login', username='user1', pw='newpass123').status_code == 302   # 앞에서 정지돼 로그아웃된 상태
    r = send(mem, '/write', board_id=2, title='안녕', body='이건 나쁜 말 입니다 KEEPME')
    assert r.status_code == 200 and '금칙어' in r.get_data(as_text=True) and 'KEEPME' in r.get_data(as_text=True)
    assert send(mem, '/write', board_id=2, title='sp am 광고', body='x').status_code == 200
    r = send(mem, f'/p/{mine}/edit', title='내글', body='나쁜말 EDITKEEP')
    assert r.status_code == 200 and 'EDITKEEP' in r.get_data(as_text=True)
    send(mem, f'/p/{mine}/comment', body='spam')
    assert row('SELECT body FROM post WHERE id=?', mine)['body'] == '원래내용'
    assert row('SELECT COUNT(*) n FROM post')['n'] == n0 + 1 and row('SELECT COUNT(*) n FROM comment')['n'] == c0
    assert send(mem, '/write', board_id=2, title='정상 글', body='ok').status_code == 302
    assert send(adm, '/write', board_id=2, title='나쁜말 안내', body='x').status_code == 302   # 운영자는 통과
    # 전화·문자 버튼, 홈 화면 바로가기(manifest), 인기글 고정
    home = adm.get('/').get_data(as_text=True)
    with m.app.app_context():
        num = m.tel(m.settings()['cover_phone'])   # 앞 단계에서 설정을 바꿨으므로 저장된 번호로 확인
    assert num and f'href="tel:{num}"' in home and f'href="sms:{num}"' in home and 'id="a2hs"' in home
    assert m.tel('010-7389.7271 ') == '01073897271'
    assert 'property="og:image" content="https://ex.kr/static/img/og.jpg"' in adm.get('/', base_url='http://ex.kr', headers={'X-Forwarded-Proto': 'https'}).get_data(as_text=True)
    assert adm.get('/sw.js').mimetype == 'application/javascript'
    mf = adm.get('/manifest.webmanifest')
    assert mf.status_code == 200 and mf.get_json()['icons'][0]['sizes'] == '192x192'
    with m.app.app_context():   # 공지는 전체글보기에서도 맨 위, '-' 그룹 게시판은 인기글 바로 아래
        m.run("INSERT INTO post(board_id,user_id,title,notice) VALUES(1,1,'TOPNOTICE',1)")
        m.run("INSERT INTO post(board_id,user_id,title) VALUES(2,1,'LATEST')")
        tops = [r['name'] for r in m.q("SELECT b.name FROM board b JOIN board_group g ON g.id=b.group_id WHERE g.name='-' ORDER BY b.ord")]
    allp = adm.get('/all').get_data(as_text=True)
    assert allp.index('TOPNOTICE') < allp.index('LATEST')
    with m.app.app_context():   # 새 글 N 표시: 24시간 안에 쓴 글만
        m.run("INSERT INTO post(board_id,user_id,title,created) VALUES(2,1,'OLDPOST',datetime('now','localtime','-2 day'))")
    al = adm.get('/all').get_data(as_text=True)
    line = lambda t: al[al.index(t):al.index('</li>', al.index(t))]
    assert 'class="nw"' in line('LATEST') and 'class="nw"' not in line('OLDPOST')
    # 본문 표: | 로 시작하는 줄 → 표, 내용은 이스케이프
    with m.app.app_context():
        tp = m.run("INSERT INTO post(board_id,user_id,title,body) VALUES(2,1,'표글',?)",
                   '위\n| 이름 | 시간 |\n| 초희 | <b>10:00</b> |\n아래 | 그냥 글')
        assert '초희▶야간반' in m.table_tpl() and '<th>테라피스트</th>' in m.table_tpl()
    h = adm.get(f'/p/{tp}').get_data(as_text=True)
    assert '<th>이름</th><th>시간</th>' in h and '<td>초희</td><td>&lt;b&gt;10:00&lt;/b&gt;</td>' in h and '아래 | 그냥 글' in h
    # 예전 글을 수정 화면에서 열면 표가 편집기 안의 표로 들어온다
    assert '<th>이름</th><th>시간</th>' in adm.get(f'/p/{tp}/edit').get_data(as_text=True)
    # 맨 위 묶음: 전체글보기 → 출근부 → 후기 → 전체공지, 출근부는 운영자만 작성, 글쓰기 목록에서도 맨 위
    assert tops == ['출근부', '더로웰 후기']
    nav = allp[allp.index('class="menu"'):allp.index('</nav>', allp.index('class="menu"'))]
    assert nav.index('전체글보기') < nav.index('>출근부<') < nav.index('>더로웰 후기<') < nav.index('전체공지') and nav.count('출근부') == 1
    assert '인기글' not in allp and adm.get('/popular').status_code == 404
    wf = adm.get('/write').get_data(as_text=True)
    assert wf.index('>출근부</option>') < wf.index('>더로웰 후기</option>') < wf.index('&gt; 이용&amp;가격안내</option>')
    assert row("SELECT admin_only FROM board WHERE name='출근부'")['admin_only'] == 1
    assert '>출근부</option>' not in mem.get('/write').get_data(as_text=True)
    # 통계: 쿠키를 돌려준 브라우저만 실사용자(로봇·1회성 무쿠키 접속 제외), 게시판 조회, 관리자 화면
    real = lambda: row(f"SELECT COUNT(*) c FROM visit WHERE {m.REAL} AND day={m.TODAY}")['c']
    r0, a0 = real(), row('SELECT COUNT(*) c FROM visit')['c']
    m.app.test_client().get('/', headers={'User-Agent': 'Mozilla/5.0 (compatible; Googlebot/2.1)'})
    assert row('SELECT COUNT(*) c FROM visit')['c'] == a0, '로봇이 기록됨'
    m.app.test_client().get('/')                                   # 쿠키를 안 돌려주는 1회 접속
    assert real() == r0 and row('SELECT COUNT(*) c FROM visit')['c'] == a0 + 1
    v = m.app.test_client()
    v.get('/'); v.get('/b/2'); v.get('/b/2')                        # 두 번째 요청부터 쿠키가 따라옴
    assert real() == r0 + 1
    vid = v.get_cookie('vid').value
    assert row('SELECT hits FROM visit WHERE vid=?', vid)['hits'] == 3
    assert row('SELECT hits FROM board_view WHERE vid=? AND board_id=2', vid)['hits'] == 2
    st = adm.get('/admin/stats')
    assert st.status_code == 200 and '게시판별 조회' in st.get_data(as_text=True)
    assert mem.get('/admin/stats').status_code == 403
    print('OK')


if __name__ == '__main__':
    main()
