// Мост к WhatsApp (Baileys): login | status | send. Вызывается из whatsapp_/whatsapp_.py.
// Весь вывод — строки JSON в stdout; QR и журнал библиотеки — в stderr.
//
//   node bridge.mjs login
//   node bridge.mjs status
//   node bridge.mjs send --to 380501234567 [--text "…"] [--file путь]… [--caption "…"]
//
// Сессия (ключи входа) лежит ВНЕ репозитория: WHATSAPP_SESSION_DIR, по умолчанию
// ~/.local/share/py_modules/whatsapp_session, права 700. Кто прочёл эту папку — пишет с вашего номера.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import makeWASocket, {DisconnectReason, fetchLatestBaileysVersion, useMultiFileAuthState}
    from '@whiskeysockets/baileys';
import pino from 'pino';
import qrcode from 'qrcode-terminal';

const SESSION = process.env.WHATSAPP_SESSION_DIR
    || path.join(os.homedir(), '.local/share/py_modules/whatsapp_session');
const OPEN_TIMEOUT_MS = 45_000;
const LOGIN_TIMEOUT_MS = 180_000;

const FLUSH_MS = 4000;   // Baileys пишет ключи асинхронно: выйти раньше — получить пустой creds.json
const flush = () => new Promise((r) => setTimeout(r, FLUSH_MS));
function hasCreds() {
    try { return Boolean(JSON.parse(fs.readFileSync(path.join(SESSION, 'creds.json'), 'utf8')).me?.id); }
    catch { return false; }
}

const out = (obj) => process.stdout.write(JSON.stringify(obj) + '\n');
const die = (error, code = 1) => { out({ok: false, error}); process.exit(code); };

function args(argv) {
    const got = {file: []};
    for (let i = 0; i < argv.length; i++) {
        const key = argv[i];
        if (!key.startsWith('--')) continue;
        const name = key.slice(2);
        const value = argv[++i];
        if (name === 'file') got.file.push(value); else got[name] = value;
    }
    return got;
}

async function connect({qr = false, timeout = OPEN_TIMEOUT_MS} = {}) {
    fs.mkdirSync(SESSION, {recursive: true, mode: 0o700});
    fs.chmodSync(SESSION, 0o700);
    const {state, saveCreds} = await useMultiFileAuthState(SESSION);
    const {version} = await fetchLatestBaileysVersion();
    return new Promise((resolve, reject) => {
        let sock;
        const start = () => {
            sock = makeWASocket({version, auth: state, logger: pino({level: 'silent'}),
                                 printQRInTerminal: false, markOnlineOnConnect: false,
                                 syncFullHistory: false});
            sock.ev.on('creds.update', saveCreds);
            sock.ev.on('connection.update', ({connection, lastDisconnect, qr: code}) => {
                if (code && qr) { process.stderr.write('Отсканируйте QR: WhatsApp → Связанные устройства\n');
                                  qrcode.generate(code, {small: true}, (s) => process.stderr.write(s + '\n')); }
                if (code && !qr) { reject(new Error('сессии нет — сначала `login`')); sock.end(); return; }
                if (connection === 'open') resolve(sock);
                if (connection === 'close') {
                    const status = lastDisconnect?.error?.output?.statusCode;
                    if (status === DisconnectReason.loggedOut) reject(new Error('сессия отозвана — нужен новый `login`'));
                    else if (status === DisconnectReason.restartRequired) start();   // после QR — штатный перезапуск
                    else reject(new Error('соединение закрыто: ' + (lastDisconnect?.error?.message || status)));
                }
            });
        };
        start();
        setTimeout(() => reject(new Error('нет ответа от WhatsApp за ' + timeout / 1000 + ' с')), timeout);
    });
}

function jid(to) {
    const digits = String(to || '').replace(/[^\d]/g, '');
    if (digits.length < 8) die('номер должен быть в международном формате, цифрами: 380501234567');
    return digits + '@s.whatsapp.net';
}

const MIME = {'.pdf': 'application/pdf', '.html': 'text/html', '.csv': 'text/csv', '.txt': 'text/plain',
              '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
              '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
              '.zip': 'application/zip', '.json': 'application/json'};
const IMAGES = new Set(['.jpg', '.jpeg', '.png', '.webp']);

async function send(opt) {
    const to = jid(opt.to);
    if (!opt.text && !opt.file.length) die('нечего отправлять: ни --text, ни --file');
    const sock = await connect();
    try {
        const [found] = await sock.onWhatsApp(to);
        if (!found?.exists) die('на этом номере нет WhatsApp: ' + opt.to);
        const ids = [];
        for (const file of opt.file) {
            if (!fs.existsSync(file) || fs.statSync(file).size === 0) die('файл пуст или не найден: ' + file);
            const ext = path.extname(file).toLowerCase();
            const body = IMAGES.has(ext) ? {image: fs.readFileSync(file), caption: opt.caption || undefined}
                : {document: fs.readFileSync(file), fileName: path.basename(file),
                   mimetype: MIME[ext] || 'application/octet-stream', caption: opt.caption || undefined};
            ids.push((await sock.sendMessage(found.jid, body)).key.id);
        }
        if (opt.text) ids.push((await sock.sendMessage(found.jid, {text: opt.text})).key.id);
        await new Promise((r) => setTimeout(r, 2500));   // дать сообщениям уйти до закрытия сокета
        await flush();
        out({ok: true, to: found.jid, ids});
    } finally { sock.end(); }
}

const [cmd, ...rest] = process.argv.slice(2);
try {
    if (cmd === 'login') {
        const sock = await connect({qr: true, timeout: LOGIN_TIMEOUT_MS});
        await flush();
        if (!hasCreds()) die('вход не сохранился (creds.json пуст) — повторите `login`');
        out({ok: true, me: sock.user?.id});
        sock.end();
    } else if (cmd === 'status') {
        if (!hasCreds()) die('сессии нет — сначала `login`', 2);
        const sock = await connect();
        await flush();
        out({ok: true, me: sock.user?.id});
        sock.end();
    } else if (cmd === 'send') {
        await send(args(rest));
    } else die('команда: login | status | send');
    process.exit(0);
} catch (e) { die(String(e.message || e)); }
