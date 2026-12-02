"""GEO 검색식 비교기 로컬 서버 (Python 표준 라이브러리만 사용).

- http://localhost:8766/ 에서 비교기 화면을 제공한다.
- /proxy?url=... 는 NCBI GEO 파일(ftp.ncbi.nlm.nih.gov/geo, www.ncbi.nlm.nih.gov/geo)만 받아서 전달한다.
  브라우저가 직접 받을 수 없는 RNA-seq count 표 등을 위해서다. 받은 파일은 cache 폴더에 보관한다.
- 127.0.0.1 에만 열리며, 다른 사이트에서 보낸 요청은 거절한다.
"""
import argparse
import hashlib
import shutil
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
PAGE = HERE / 'GEO_검색식_비교기.html'
if not PAGE.exists():
    PAGE = HERE / 'index.html'
CACHE = HERE / 'cache'
ALLOWED = {
    'ftp.ncbi.nlm.nih.gov': ('/geo/',),
    'www.ncbi.nlm.nih.gov': ('/geo/download/', '/geo/query/'),
}
CACHE_DAYS = 14
LOCKS = {}
LOCKS_GUARD = threading.Lock()


def allowed(url):
    parts = urlsplit(url)
    prefixes = ALLOWED.get(parts.hostname or '')
    return parts.scheme == 'https' and prefixes is not None and parts.path.startswith(prefixes)


def lock_for(key):
    with LOCKS_GUARD:
        return LOCKS.setdefault(key, threading.Lock())


class Handler(BaseHTTPRequestHandler):
    server_version = 'GEOCompare/1.0'

    def log_message(self, fmt, *args):
        sys.stderr.write('%s %s\n' % (time.strftime('%H:%M:%S'), fmt % args))

    def guard(self):
        port = self.server.server_port
        host = self.headers.get('Host', '')
        ok_hosts = {f'localhost:{port}', f'127.0.0.1:{port}'}
        origin = self.headers.get('Origin')
        site = self.headers.get('Sec-Fetch-Site')
        if host not in ok_hosts or (origin and origin != f'http://{host}') or site == 'cross-site':
            self.send_error(HTTPStatus.FORBIDDEN)
            return False
        return True

    def send_file(self, path, mime, extra=None):
        size = path.stat().st_size
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(size))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        with path.open('rb') as f:
            shutil.copyfileobj(f, self.wfile, 1 << 20)

    def do_GET(self):
        if not self.guard():
            return
        parts = urlsplit(self.path)
        if unquote(parts.path) in ('/', '/index.html', '/' + PAGE.name):
            self.send_file(PAGE, 'text/html; charset=utf-8')
            return
        if parts.path == '/health':
            body = b'{"ok":true,"proxy":true}'
            self.send_response(HTTPStatus.OK)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parts.path == '/proxy':
            url = parse_qs(parts.query).get('url', [''])[0]
            self.proxy(url, parse_qs(parts.query).get('fresh', ['0'])[0] == '1')
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def proxy(self, url, fresh):
        if not allowed(url):
            self.send_error(HTTPStatus.BAD_REQUEST, 'Only NCBI GEO URLs are allowed', 'NCBI GEO 주소만 받을 수 있습니다')
            return
        key = hashlib.sha256(url.encode()).hexdigest()[:32]
        CACHE.mkdir(exist_ok=True)
        target = CACHE / key
        meta = CACHE / (key + '.type')
        with lock_for(key):
            want_gz = '.gz' in url.rsplit('/', 1)[-1]
            stale = not target.exists() or fresh or (time.time() - target.stat().st_mtime > CACHE_DAYS * 86400)
            if not stale and want_gz:
                with target.open('rb') as f:
                    stale = f.read(2) != b'\x1f\x8b'
            if stale:
                try:
                    req = Request(url, headers={'User-Agent': 'geo-query-compare/1.0 (local research tool)'})
                    with urlopen(req, timeout=120) as resp:
                        final = resp.geturl()
                        host = urlsplit(final).hostname or ''
                        if not host.endswith('nih.gov'):
                            raise URLError('NCBI 밖으로 이동하는 주소라 받지 않았습니다: ' + host)
                        tmp = target.with_suffix('.part')
                        with tmp.open('wb') as f:
                            shutil.copyfileobj(resp, f, 1 << 20)
                        if want_gz:
                            with tmp.open('rb') as f:
                                if f.read(2) != b'\x1f\x8b':
                                    tmp.unlink()
                                    raise URLError('NCBI가 압축 파일 대신 다른 페이지를 돌려주었습니다 (최종 주소: ' + final + ')')
                        tmp.replace(target)
                        meta.write_text(resp.headers.get('Content-Type', 'application/octet-stream'), encoding='utf-8')
                except HTTPError as exc:
                    self.send_error(exc.code if exc.code in (403, 404, 410) else 502, f'NCBI returned {exc.code}')
                    return
                except (URLError, TimeoutError, OSError) as exc:
                    self.send_error(HTTPStatus.BAD_GATEWAY, 'Could not reach NCBI', f'NCBI에 연결하지 못했습니다: {exc}')
                    return
        mime = meta.read_text(encoding='utf-8') if meta.exists() else 'application/octet-stream'
        self.send_file(target, mime, {'X-From-Cache': '0' if stale else '1'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as server:
        url = f'http://localhost:{server.server_port}/'
        print(f'GEO 검색식 비교기: {url}  (끄려면 이 창을 닫거나 Ctrl+C)', flush=True)
        if not args.no_browser:
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
