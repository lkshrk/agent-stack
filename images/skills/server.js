import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import http from 'node:http';
import { toNodeHandler } from '@modelcontextprotocol/node';
import { createMcpHandler, McpServer } from '@modelcontextprotocol/server';
import { loadSkills } from '@modelcontextprotocol/server/ext/skills/node';

const { ROOT = '/srv', PORT = '8080', PUBLIC_URL } = process.env;
const sources = JSON.parse(await readFile(`${ROOT}/catalog.json`, 'utf8'));
const skills = await loadSkills(`${ROOT}/skills`, { strict: true });
if (process.argv.includes('--check')) process.exit();
if (!PUBLIC_URL?.startsWith('https://')) throw new Error('PUBLIC_URL must be the https:// address clients download plugins from');

const files = new Map();
const plugins = [];
for (const { name, description } of sources) {
  const zip = await readFile(`${ROOT}/plugins/${name}.zip`);
  files.set(`/plugins/${name}.zip`, ['application/zip', zip]);
  const sha256 = createHash('sha256').update(zip).digest('hex');
  plugins.push({ name, description, source: { source: 'archive', url: `${PUBLIC_URL}/plugins/${name}.zip`, sha256 } });
}
const marketplace = { name: 'h-cloud', owner: { name: 'h-cloud' }, plugins };
files.set('/marketplace.json', ['application/json', JSON.stringify(marketplace)]);
files.set('/healthz', ['text/plain', 'ok']);

const mcp = toNodeHandler(createMcpHandler(() => {
  const server = new McpServer({ name: 'skills', version: '1.0.0' });
  skills.attach(server);
  return server;
}));

const server = http.createServer((req, res) => {
  const { pathname } = new URL(req.url, 'http://localhost');
  if (pathname === '/mcp') return mcp(req, res);
  const file = files.get(pathname);
  if (!file || !['GET', 'HEAD'].includes(req.method)) return res.writeHead(404).end();
  res.writeHead(200, { 'content-type': file[0], 'content-length': Buffer.byteLength(file[1]) });
  res.end(req.method === 'HEAD' ? undefined : file[1]);
});
server.listen(Number(PORT));
process.on('SIGTERM', () => {
  server.close(() => process.exit());
  server.closeAllConnections();
});
