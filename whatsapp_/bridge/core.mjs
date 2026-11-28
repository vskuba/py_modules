// Общее ядро моста WhatsApp: пути, подключение, отправка. Зовут bridge.mjs (разовые команды) и listen.mjs.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import makeWASocket, {DisconnectReason, fetchLatestBaileysVersion, useMultiFileAuthState}
    from '@whiskeysockets/baileys';
import pino from 'pino';
import qrcode from 'qrcode-terminal';

export {DisconnectReason};
export const HOME = process.env.WHATSAPP_HOME || path.join(os.homedir(), '.local/share/py_modules');
export const SESSION = process.env.WHATSAPP_SESSION_DIR || path.join(HOME, 'whatsapp_session');
export const INBOX = path.join(HOME, 'whatsapp_inbox.jsonl');
export const SOCK = path.join(HOME, 'whatsapp.sock');
export const PIDFILE = path.join(HOME, 'whatsapp_listener.pid');
const OPEN_TIMEOUT_MS = 45_000;
const FLUSH_MS = 4000;   // Baileys пишет ключи асинхронно: выйти раньше — получить пустой creds.json

export const out = (obj) => process.stdout.write(JSON.stringify(obj) + '\n');
export const die = (error, code = 1) => { out({ok: false, error}); process.exit(code); };
export const flush = () => new Promise((r) => setTimeout(r, FLUSH_MS));

export function hasCreds() {
    try { return Boolean(JSON.parse(fs.readFileSync(path.join(SESSION, 'creds.json'), 'utf8')).me?.id); }
    catch { return false; }
}

export async function makeSock() {
    fs.mkdirSync(SESSION, {recursive: true, mode: 0o700});
    fs.chmodSync(SESSION, 0o700);
    const {state, saveCreds} = await useMultiFileAuthState(SESSION);
    const {version} = await fetchLatestBaileysVersion();
    const sock = makeWASocket({version, auth: state, logger: pino({level: 'silent'}),
                               printQRInTerminal: false, markOnlineOnConnect: false, syncFullHistory: false});
    sock.ev.on('creds.update', saveCreds);
    return sock;
}

// Одно подключение «до open». qr=true — показывать QR для привязки (login).
export async function connect({qr = false, timeout = OPEN_TIMEOUT_MS} = {}) {
    return new Promise((resolve, reject) => {
        const start = async () => {
            const sock = await makeSock();
            sock.ev.on('connection.update', ({connection, lastDisconnect, qr: code}) => {
                if (code && qr) { process.stderr.write('Отсканируйте QR: WhatsApp → Связанные устройства\n');
                                  qrcode.generate(code, {small: true}, (s) => process.stderr.write(s + '\n')); }
                if (code && !qr) { reject(new Error('сессии нет — сначала `login`')); sock.end(); return; }
                if (connection === 'open') resolve(sock);
                if (connection === 'close') {
                    const status = lastDisconnect?.error?.output?.statusCode;
                    if (status === DisconnectReason.loggedOut) reject(new Error('сессия отозвана — нужен новый `login`'));
                    else if (status === DisconnectReason.restartRequired) start();   // после QR — штатный перезапуск
                    else if (status === DisconnectReason.connectionReplaced) reject(new Error('номер занят другим подключением (слушатель?)'));
                    else reject(new Error('соединение закрыто: ' + (lastDisconnect?.error?.message || status)));
                }
            });
        };
        start();
        setTimeout(() => reject(new Error('нет ответа от WhatsApp за ' + timeout / 1000 + ' с')), timeout);
    });
}

export function jid(to) {
    const digits = String(to || '').replace(/[^\d]/g, '');
    if (digits.length < 8) throw new Error('номер должен быть в международном формате, цифрами: 380501234567');
    return digits + '@s.whatsapp.net';
}

const MIME = {'.pdf': 'application/pdf', '.html': 'text/html', '.csv': 'text/csv', '.txt': 'text/plain',
              '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
              '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
              '.zip': 'application/zip', '.json': 'application/json'};
const IMAGES = new Set(['.jpg', '.jpeg', '.png', '.webp']);

// Отправить текст и файлы на подключённом сокете; вернуть {ok, to, ids}. Любой отказ — исключение.
export async function sendTo(sock, opt) {
    const files = opt.file || [];
    if (!opt.text && !files.length) throw new Error('нечего отправлять: ни --text, ни --file');
    const [found] = await sock.onWhatsApp(jid(opt.to));
    if (!found?.exists) throw new Error('на этом номере нет WhatsApp: ' + opt.to);
    const ids = [];
    for (const file of files) {
        if (!fs.existsSync(file) || fs.statSync(file).size === 0) throw new Error('файл пуст или не найден: ' + file);
        const ext = path.extname(file).toLowerCase();
        const body = IMAGES.has(ext) ? {image: fs.readFileSync(file), caption: opt.caption || undefined}
            : {document: fs.readFileSync(file), fileName: path.basename(file),
               mimetype: MIME[ext] || 'application/octet-stream', caption: opt.caption || undefined};
        ids.push((await sock.sendMessage(found.jid, body)).key.id);
    }
    if (opt.text) ids.push((await sock.sendMessage(found.jid, {text: opt.text})).key.id);
    return {ok: true, to: found.jid, ids};
}
