import http from 'http';
import fs from 'fs';
import path from 'path';
import url from 'url';

const PORT = process.env.PORT || 8000;
const ROOT = path.dirname(url.fileURLToPath(import.meta.url));
const { readFile } = fs.promises;

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

const STATIC_EXTENSIONS = new Set(['.html', '.css', '.js', '.json']);

function sendJson(res, statusCode, data) {
  const body = JSON.stringify(data);
  res.writeHead(statusCode, { 'Content-Type': 'application/json; charset=utf-8' });
  res.end(body);
}

async function tryServeFile(res, filePath) {
  try {
    const data = await readFile(filePath);
    const ext = path.extname(filePath).toLowerCase();
    const contentType = MIME_TYPES[ext] || 'application/octet-stream';
    res.writeHead(200, { 'Content-Type': contentType });
    res.end(data);
    return true;
  } catch {
    return false;
  }
}

const server = http.createServer(async (req, res) => {
  try {
    const parsedUrl = new url.URL(req.url, 'http://localhost');
    const pathname = decodeURIComponent(parsedUrl.pathname);
    const method = req.method;

    // GET /api/health — read from api/health.json
    if (pathname === '/api/health' && method === 'GET') {
      try {
        const data = await readFile(path.join(ROOT, 'api', 'health.json'), 'utf-8');
        sendJson(res, 200, JSON.parse(data));
      } catch {
        sendJson(res, 404, { error: 'health.json not found' });
      }
      return;
    }

    // POST /api/refresh
    if (pathname === '/api/refresh' && method === 'POST') {
      sendJson(res, 200, { message: '数据刷新需重新部署', run_id: null });
      return;
    }

    // GET /api/prices/linkage?indicator=<code>
    if (pathname === '/api/prices/linkage' && method === 'GET') {
      const indicator = parsedUrl.searchParams.get('indicator');
      if (indicator) {
        const safeIndicator = path.basename(indicator);
        const filePath = path.join(ROOT, 'api', 'linkage', `${safeIndicator}.json`);
        const served = await tryServeFile(res, filePath);
        if (!served) {
          sendJson(res, 200, {});
        }
      } else {
        sendJson(res, 200, {});
      }
      return;
    }

    // Other API routes → 404
    if (pathname === '/api' || pathname.startsWith('/api/')) {
      sendJson(res, 404, { error: 'Not found' });
      return;
    }

    // Static files / SPA mode
    if (method === 'GET') {
      const publicDir = path.join(ROOT, 'public');

      let relativePath = pathname;
      if (relativePath === '/') {
        relativePath = '/index.html';
      } else {
        const ext = path.extname(relativePath).toLowerCase();
        if (!STATIC_EXTENSIONS.has(ext)) {
          relativePath += '.html';
        }
      }

      const filePath = path.join(publicDir, relativePath);

      // Security: prevent path traversal outside public/
      if (filePath.startsWith(publicDir + path.sep)) {
        const served = await tryServeFile(res, filePath);
        if (served) return;
      }

      // SPA fallback: serve index.html
      const indexPath = path.join(publicDir, 'index.html');
      const indexServed = await tryServeFile(res, indexPath);
      if (!indexServed) {
        sendJson(res, 404, { error: 'Not found' });
      }
      return;
    }

    sendJson(res, 404, { error: 'Not found' });
  } catch {
    if (!res.headersSent) {
      sendJson(res, 500, { error: 'Internal server error' });
    }
  }
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`Server running on 0.0.0.0:${PORT}`);
});
