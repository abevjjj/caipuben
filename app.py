#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
菜谱本 - Flask 后端
端口: 5008
数据: data/recipes.json
配置: config.json  (password, secret_key, printer_ip, printer_port)
"""

import json, os, time, socket, re, datetime
from functools import wraps
from flask import Flask, request, jsonify, session, send_from_directory

BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
DATA_DIR   = os.path.join(BASE_DIR, 'data')
DATA_FILE  = os.path.join(DATA_DIR, 'recipes.json')
CFG_FILE   = os.path.join(BASE_DIR, 'config.json')
STATIC_DIR = os.path.join(BASE_DIR, 'static')

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path='')

# ── 配置 ───────────────────────────────────────────────────
def load_cfg():
    if not os.path.exists(CFG_FILE):
        default = {
            "password":     "123456",
            "secret_key":   os.urandom(32).hex(),
            "printer_ip":   "",
            "printer_port": 9100
        }
        with open(CFG_FILE, 'w', encoding='utf-8') as f:
            json.dump(default, f, ensure_ascii=False, indent=2)
        print(f"[菜谱本] 已创建配置文件: {CFG_FILE}")
        print(f"[菜谱本] 默认密码: 123456  请修改 config.json")
        return default
    with open(CFG_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)

def save_cfg(c):
    with open(CFG_FILE, 'w', encoding='utf-8') as f:
        json.dump(c, f, ensure_ascii=False, indent=2)

cfg = load_cfg()
app.secret_key = bytes.fromhex(cfg['secret_key'])

# ── 数据 ───────────────────────────────────────────────────
def load_recipes():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(DATA_FILE):
        return []
    with open(DATA_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)

def save_recipes(recipes):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = DATA_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(recipes, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)

# ── 装饰器 ─────────────────────────────────────────────────
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('logged_in'):
            return jsonify({'ok': False, 'error': '未登录'}), 401
        return f(*args, **kwargs)
    return decorated

# ── ESC/POS 打印构建 ────────────────────────────────────────
def display_width(b: bytes) -> int:
    """计算 GB18030 字节串的打印列数（双字节字符占2列）"""
    w, i = 0, 0
    while i < len(b):
        w += 2 if b[i] >= 0x80 else 1
        i += 2 if b[i] >= 0x80 else 1
    return w

def fmt_amount(val, unit):
    if unit in ('g', '克') and val >= 1000:
        s = f'{val/1000:.2f}'.rstrip('0').rstrip('.')
        return f'{s} kg'
    if unit in ('ml', '毫升') and val >= 1000:
        s = f'{val/1000:.2f}'.rstrip('0').rstrip('.')
        return f'{s} L'
    s = f'{round(val,2):.2f}'.rstrip('0').rstrip('.')
    return f'{s} {unit}'

def build_escpos(recipe, multiplier=1.0):
    ESC = b'\x1b'
    GS  = b'\x1d'
    COLS = 32   # 80mm @ 12cpi 约32中文字符列

    def enc(s): return s.encode('gb18030', errors='replace')

    buf = bytearray()

    # 初始化打印机
    buf += ESC + b'@'
    buf += ESC + b'3' + bytes([36])       # 行间距

    # ── 菜名：居中 + 双倍大小 + 加粗 ──
    buf += ESC + b'a\x01'                 # 居中
    buf += GS  + b'!\x11'                 # 宽×2 高×2
    buf += ESC + b'E\x01'                 # 加粗
    buf += enc(recipe['title']) + b'\n'
    buf += GS  + b'!\x00'
    buf += ESC + b'E\x00'

    # 分割线
    buf += ESC + b'a\x00'
    buf += enc('─' * COLS) + b'\n'

    # ── 原料 ──
    buf += ESC + b'E\x01'
    buf += enc('【原 料】') + b'\n'
    buf += ESC + b'E\x00'

    for ing in recipe.get('ingredients', []):
        scaled = ing['base'] * multiplier
        name_b   = enc(ing['name'])
        amount_b = enc(fmt_amount(scaled, ing['unit']))
        nw = display_width(name_b)
        aw = display_width(amount_b)
        # bullet + 名称 + 空格填充 + 用量右对齐
        pad = max(1, COLS - 2 - nw - aw)
        buf += enc('· ') + name_b + b' ' * pad + amount_b + b'\n'

    # 分割线
    buf += enc('─' * COLS) + b'\n'

    # ── 步骤 ──
    steps = recipe.get('steps', [])
    if steps:
        buf += ESC + b'E\x01'
        buf += enc('【步 骤】') + b'\n'
        buf += ESC + b'E\x00'
        for i, step in enumerate(steps, 1):
            clean = re.sub(r'^\d+[、.。\s]+', '', step.strip())
            # 序号加粗，内容正常
            buf += ESC + b'E\x01'
            num_b = enc(f'{i}.')
            buf += num_b
            buf += ESC + b'E\x00'
            buf += b' ' + enc(clean) + b'\n'
        buf += enc('─' * COLS) + b'\n'

    # ── 页脚 ──
    buf += ESC + b'a\x01'
    ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    buf += enc(f'打印: {ts}') + b'\n'
    buf += ESC + b'a\x00'

    # 走纸 + 切纸
    buf += b'\n\n\n'
    buf += GS + b'V\x42\x00'

    return bytes(buf)

# ── 路由：静态页面 ──────────────────────────────────────────
@app.route('/')
def index():
    return send_from_directory(STATIC_DIR, 'index.html')

# ── 路由：认证 ──────────────────────────────────────────────
@app.route('/api/login', methods=['POST'])
def login():
    data = request.get_json(force=True)
    if data.get('password') == cfg['password']:
        session['logged_in'] = True
        session.permanent = False
        return jsonify({'ok': True})
    return jsonify({'ok': False, 'error': '密码错误'}), 403

@app.route('/api/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({'ok': True})

@app.route('/api/auth-status')
def auth_status():
    return jsonify({'logged_in': bool(session.get('logged_in'))})

# ── 路由：菜谱 CRUD ─────────────────────────────────────────
@app.route('/api/recipes', methods=['GET'])
def get_recipes():
    return jsonify(load_recipes())

@app.route('/api/recipes', methods=['POST'])
@login_required
def add_recipe():
    recipe = request.get_json(force=True)
    recipes = load_recipes()
    if any(r['title'] == recipe['title'] for r in recipes):
        return jsonify({'ok': False, 'error': f"已有同名菜谱「{recipe['title']}」"}), 409
    recipe['id'] = int(time.time() * 1000)
    recipes.insert(0, recipe)
    save_recipes(recipes)
    return jsonify({'ok': True, 'recipe': recipe})

@app.route('/api/recipes/<int:recipe_id>', methods=['PUT'])
@login_required
def update_recipe(recipe_id):
    data = request.get_json(force=True)
    recipes = load_recipes()
    idx = next((i for i, r in enumerate(recipes) if r['id'] == recipe_id), None)
    if idx is None:
        return jsonify({'ok': False, 'error': '菜谱不存在'}), 404
    if any(r['title'] == data['title'] and r['id'] != recipe_id for r in recipes):
        return jsonify({'ok': False, 'error': f"已有同名菜谱「{data['title']}」"}), 409
    data['id'] = recipe_id
    recipes[idx] = data
    save_recipes(recipes)
    return jsonify({'ok': True, 'recipe': data})

@app.route('/api/recipes/<int:recipe_id>', methods=['DELETE'])
@login_required
def delete_recipe(recipe_id):
    recipes = load_recipes()
    new_list = [r for r in recipes if r['id'] != recipe_id]
    if len(new_list) == len(recipes):
        return jsonify({'ok': False, 'error': '菜谱不存在'}), 404
    save_recipes(new_list)
    return jsonify({'ok': True})

# ── 路由：打印机设置 ────────────────────────────────────────
@app.route('/api/printer', methods=['GET'])
def get_printer():
    return jsonify({
        'printer_ip':   cfg.get('printer_ip', ''),
        'printer_port': cfg.get('printer_port', 9100)
    })

@app.route('/api/printer', methods=['POST'])
@login_required
def set_printer():
    data = request.get_json(force=True)
    cfg['printer_ip']   = data.get('printer_ip', '').strip()
    cfg['printer_port'] = int(data.get('printer_port', 9100))
    save_cfg(cfg)
    return jsonify({'ok': True})

@app.route('/api/printer/test', methods=['POST'])
@login_required
def test_printer():
    ip   = cfg.get('printer_ip', '').strip()
    port = int(cfg.get('printer_port', 9100))
    if not ip:
        return jsonify({'ok': False, 'error': '未设置打印机IP'}), 400
    try:
        with socket.create_connection((ip, port), timeout=3):
            pass
        return jsonify({'ok': True, 'msg': f'连接成功 {ip}:{port}'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 502

# ── 路由：打印菜谱 ──────────────────────────────────────────
@app.route('/api/print/<int:recipe_id>', methods=['POST'])
@login_required
def print_recipe(recipe_id):
    ip   = cfg.get('printer_ip', '').strip()
    port = int(cfg.get('printer_port', 9100))
    if not ip:
        return jsonify({'ok': False, 'error': '未设置打印机IP，请先到「设置」中添加'}), 400
    recipes = load_recipes()
    recipe  = next((r for r in recipes if r['id'] == recipe_id), None)
    if not recipe:
        return jsonify({'ok': False, 'error': '菜谱不存在'}), 404
    data       = request.get_json(force=True) or {}
    multiplier = float(data.get('multiplier', 1.0))
    try:
        payload = build_escpos(recipe, multiplier)
        with socket.create_connection((ip, port), timeout=5) as sock:
            sock.sendall(payload)
        return jsonify({'ok': True})
    except socket.timeout:
        return jsonify({'ok': False, 'error': f'连接超时，请确认打印机 {ip} 在线'}), 502
    except ConnectionRefusedError:
        return jsonify({'ok': False, 'error': f'连接被拒绝 {ip}:{port}'}), 502
    except OSError as e:
        return jsonify({'ok': False, 'error': f'网络错误: {e}'}), 502

if __name__ == '__main__':
    os.makedirs(STATIC_DIR, exist_ok=True)
    print("=" * 45)
    print("  菜谱本服务启动")
    print(f"  访问地址 : http://0.0.0.0:5008")
    print(f"  配置文件 : {CFG_FILE}")
    print(f"  数据文件 : {DATA_FILE}")
    print("=" * 45)
    app.run(host='0.0.0.0', port=5008, debug=False)
