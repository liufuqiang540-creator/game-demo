import asyncio
import websockets
import json
import random

# ========== 加载地图数据 ==========
with open("game_data.json", "r", encoding="utf-8") as f:
    GAME_DATA = json.load(f)

MAP         = GAME_DATA["map"]
CHANCE_CARDS = GAME_DATA["chance_cards"]
WIN_MONEY   = 5000

# ========== 全局状态 ==========
clients    = {}   # {websocket: player_name}
game_state = {
    "started": False,
    "players": {},
    "turn_order": [],
    "current_turn": 0,
    "properties": {},
    "prop_levels": {},
}

# ========== 广播 / 单发 ==========
async def broadcast(msg):
    data = json.dumps({"type": "log", "msg": msg}, ensure_ascii=False)
    for ws in list(clients.keys()):
        try:
            await ws.send(data)
        except:
            pass

async def broadcast_state():
    state = build_state_snapshot()
    data  = json.dumps({"type": "state", "state": state}, ensure_ascii=False)
    for ws in list(clients.keys()):
        try:
            await ws.send(data)
        except:
            pass

async def send_to(ws, msg):
    try:
        await ws.send(json.dumps({"type": "log", "msg": msg}, ensure_ascii=False))
    except:
        pass

async def send_prompt(ws, prompt_type, msg):
    try:
        await ws.send(json.dumps({"type": prompt_type, "msg": msg}, ensure_ascii=False))
    except:
        pass

def build_state_snapshot():
    players_info = {}
    for name, p in game_state["players"].items():
        prop_value = sum(MAP[i]["price"] for i in p["properties"])
        players_info[name] = {
            "money":      p["money"],
            "position":   p["position"],
            "properties": p["properties"],
            "jail_turns": p["jail_turns"],
            "bankrupt":   p["bankrupt"],
            "total":      p["money"] + prop_value,
        }
    return {
        "started":     game_state["started"],
        "players":     players_info,
        "turn_order":  game_state["turn_order"],
        "current_turn": game_state["current_turn"],
        "properties":  game_state["properties"],
        "prop_levels": game_state["prop_levels"],
        "player_list": list(clients.values()),
    }

def get_ws(name):
    for ws, n in clients.items():
        if n == name:
            return ws
    return None

def save_game():
    with open("save_data.json", "w", encoding="utf-8") as f:
        json.dump(game_state, f, ensure_ascii=False, indent=2)

# ========== 总资产 ==========
def total_assets(player):
    prop_value = sum(MAP[i]["price"] for i in player["properties"])
    return player["money"] + prop_value

# ========== 胜负检查 ==========
async def check_game_over():
    for name, p in game_state["players"].items():
        if not p["bankrupt"] and total_assets(p) >= WIN_MONEY:
            assets = total_assets(p)
            await broadcast(f"[游戏结束] 🎉 恭喜 {name} 总资产达到 {assets} 元，获得胜利！")
            rank = sorted(game_state["players"].items(),
                          key=lambda x: total_assets(x[1]), reverse=True)
            for i, (n, p2) in enumerate(rank):
                if p2["bankrupt"]:
                    status = "💀破产"
                else:
                    status = f"总资产{total_assets(p2)}元"
                await broadcast(f"  第{i+1}名：{n} — {status}")
            game_state["started"] = False
            await broadcast_state()
            return True

    alive = [n for n, p in game_state["players"].items() if not p["bankrupt"]]
    if len(alive) == 1:
        winner = alive[0]
        await broadcast(f"[游戏结束] 🎉 其他玩家全部破产，{winner} 获得胜利！")
        game_state["started"] = False
        await broadcast_state()
        return True
    return False

# ========== 下一回合 ==========
async def next_turn():
    if await check_game_over():
        return
    order = game_state["turn_order"]
    total = len(order)
    for _ in range(total):
        game_state["current_turn"] = (game_state["current_turn"] + 1) % total
        name = order[game_state["current_turn"]]
        if not game_state["players"][name]["bankrupt"]:
            ws = get_ws(name)
            await broadcast(f"[回合] 现在轮到 {name} 的回合")
            await broadcast_state()
            if ws:
                await send_prompt(ws, "your_turn", f"轮到你了！请掷骰子")
            return

# ========== 落地处理 ==========
async def handle_land(name, position):
    cell   = MAP[position]
    ws     = get_ws(name)
    player = game_state["players"][name]

    await broadcast(f"[移动] {name} 移动到 {cell['name']}（格子{position}）")
    await broadcast_state()

    if cell["type"] == "start":
        player["money"] += 200
        await broadcast(f"[起点] {name} 经过起点，获得200元！")

    elif cell["type"] in ("property", "station"):
        owner = game_state["properties"].get(str(position))
        if owner is None:
            await send_prompt(ws, "ask_buy",
                f"{cell['name']} 无人拥有，售价{cell['price']}元，你有{player['money']}元。是否购买？")
            player["waiting_buy"] = position
            return

        elif owner == name:
            level = game_state["prop_levels"].get(str(position), 1)
            level_names = {1:"茅房", 2:"房子", 3:"别墅"}
            if level < 3:
                upgrade_cost = int(cell["price"] * 0.5)
                await send_prompt(ws, "ask_upgrade",
                    f"{cell['name']} 当前{level_names[level]}，升级到{level_names[level+1]}需{upgrade_cost}元，你有{player['money']}元。是否升级？")
                player["waiting_upgrade"] = position
                return
            else:
                await send_to(ws, f"[提示] {cell['name']} 已是最高级别墅")

        else:
            level      = game_state["prop_levels"].get(str(position), 1)
            multiplier = {1:1, 2:2, 3:4}[level]
            rent       = cell["rent"] * multiplier
            level_names = {1:"茅房", 2:"房子", 3:"别墅"}
            player["money"] -= rent
            game_state["players"][owner]["money"] += rent
            await broadcast(f"[租金] {name} 踩到 {owner} 的{level_names[level]}，支付{rent}元")
            if player["money"] <= 0:
                player["bankrupt"] = True
                await broadcast(f"[破产] {name} 破产了！")

    elif cell["type"] == "chance":
        card = random.choice(CHANCE_CARDS)
        player["money"] += card["money"]
        await broadcast(f"[机会] {name} 抽到：{card['text']}")
        if player["money"] <= 0:
            player["bankrupt"] = True
            await broadcast(f"[破产] {name} 破产了！")

    elif cell["type"] == "tax":
        player["money"] -= cell["rent"]
        await broadcast(f"[税务] {name} 缴纳税款{cell['rent']}元")
        if player["money"] <= 0:
            player["bankrupt"] = True
            await broadcast(f"[破产] {name} 破产了！")

    elif cell["type"] == "jail":
        player["jail_turns"] = 2
        await broadcast(f"[监狱] {name} 进入监狱，暂停2回合！")

    save_game()
    await broadcast_state()
    await next_turn()

# ========== 消息处理 ==========
async def handle_message(ws, name, data):
    msg    = data.get("action", "").strip()
    player = game_state["players"].get(name)
    if not player:
        return

    if not game_state["started"]:
        if msg == "start":
            if len(clients) >= 2:
                game_state["started"]      = True
                game_state["turn_order"]   = list(clients.values())
                game_state["current_turn"] = 0
                for n in game_state["turn_order"]:
                    game_state["players"][n].update({
                        "money":2000, "position":0, "properties":[],
                        "jail_turns":0, "bankrupt":False,
                        "waiting_buy":None, "waiting_upgrade":None
                    })
                await broadcast("[游戏] 游戏开始！每人初始资金2000元")
                first = game_state["turn_order"][0]
                await broadcast(f"[回合] 首先由 {first} 开始")
                await broadcast_state()
                first_ws = get_ws(first)
                if first_ws:
                    await send_prompt(first_ws, "your_turn", "轮到你了！请掷骰子")
            else:
                await send_to(ws, "[提示] 至少需要2名玩家才能开始")
        return

    # 等待购买
    if player.get("waiting_buy") is not None:
        pos  = player["waiting_buy"]
        cell = MAP[pos]
        if msg == "buy":
            if player["money"] >= cell["price"]:
                player["money"] -= cell["price"]
                game_state["properties"][str(pos)] = name
                game_state["prop_levels"][str(pos)] = 1
                player["properties"].append(pos)
                await broadcast(f"[购买] {name} 购买了 {cell['name']}，花费{cell['price']}元")
            else:
                await send_to(ws, "[提示] 资金不足")
        else:
            await send_to(ws, "[提示] 放弃购买")
        player["waiting_buy"] = None
        save_game()
        await broadcast_state()
        await next_turn()
        return

    # 等待升级
    if player.get("waiting_upgrade") is not None:
        pos          = player["waiting_upgrade"]
        cell         = MAP[pos]
        upgrade_cost = int(cell["price"] * 0.5)
        if msg == "upgrade":
            if player["money"] >= upgrade_cost:
                player["money"] -= upgrade_cost
                lv = game_state["prop_levels"].get(str(pos), 1) + 1
                game_state["prop_levels"][str(pos)] = lv
                level_names = {1:"茅房",2:"房子",3:"别墅"}
                new_rent    = cell["rent"] * {1:1,2:2,3:4}[lv]
                await broadcast(f"[升级] {name} 将{cell['name']}升为{level_names[lv]}！新租金{new_rent}元")
            else:
                await send_to(ws, "[提示] 资金不足")
        else:
            await send_to(ws, "[提示] 放弃升级")
        player["waiting_upgrade"] = None
        save_game()
        await broadcast_state()
        await next_turn()
        return

    # 掷骰子
    if msg == "roll":
        current_name = game_state["turn_order"][game_state["current_turn"]]
        if name != current_name:
            await send_to(ws, "[提示] 还没轮到你")
            return
        if player["jail_turns"] > 0:
            player["jail_turns"] -= 1
            await broadcast(f"[监狱] {name} 在监狱中，剩余{player['jail_turns']}回合")
            await next_turn()
            return
        dice    = random.randint(2, 12)
        old_pos = player["position"]
        new_pos = (old_pos + dice) % len(MAP)
        if new_pos < old_pos:
            player["money"] += 200
            await broadcast(f"[起点] {name} 经过起点，获得200元！")
        player["position"] = new_pos
        await broadcast(f"[骰子] {name} 掷出 {dice} 点，从{old_pos}移动到{new_pos}")
        await handle_land(name, new_pos)

# ========== WebSocket连接处理 ==========
async def handler(ws):
    # 发送欢迎
    await ws.send(json.dumps({"type":"welcome","msg":"欢迎来到大富翁！请输入名字加入游戏"}, ensure_ascii=False))

    try:
        # 第一条消息是名字
        raw = await ws.recv()
        data = json.loads(raw)
        name = data.get("name", "").strip()
        if not name:
            return

        clients[ws] = name
        game_state["players"][name] = {
            "money":2000, "position":0, "properties":[],
            "jail_turns":0, "bankrupt":False,
            "waiting_buy":None, "waiting_upgrade":None
        }
        await broadcast(f"[加入] {name} 加入了游戏！当前人数：{len(clients)}")
        await broadcast_state()
        await send_to(ws, "[提示] 等待其他玩家，2人以上可开始游戏")

        async for raw_msg in ws:
            data = json.loads(raw_msg)
            await handle_message(ws, name, data)

    except Exception as e:
        print(f"[错误] {e}")
    finally:
        name = clients.pop(ws, "未知")
        if name in game_state["players"]:
            del game_state["players"][name]
        await broadcast(f"[离开] {name} 离开了游戏")
        await broadcast_state()

# ========== 启动 ==========
async def main():
    print("=" * 45)
    print("  🎲 大富翁 WebSocket 服务器启动！")
    print("  打开浏览器访问 index.html 开始游戏")
    print("=" * 45)
    async with websockets.serve(handler, "127.0.0.1", 8765):
        await asyncio.Future()

if __name__ == "__main__":
    asyncio.run(main())