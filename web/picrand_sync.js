import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const API_BASE = "/picrand_sync";

async function fetchJson(path, options = {}) {
    const res = await api.fetchApi(API_BASE + path, {
        ...options,
        headers: {
            "Content-Type": "application/json",
            ...(options.headers || {}),
        },
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
        throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
}

async function patchBackendConfig(patch) {
    try {
        await fetchJson("/config", {
            method: "POST",
            body: JSON.stringify(patch),
        });
    } catch (err) {
        console.warn("[ComfyUI-PicRand-Sync] Failed to update config:", err);
    }
}

async function refreshFolderWidgets(targetNode = null) {
    try {
        const data = await fetchJson("/folders");
        const choices = Array.isArray(data.choices) ? data.choices : [];
        if (!choices.length) return;
        const nodes = targetNode
            ? [targetNode]
            : (app.graph?._nodes || []).filter((n) => n.comfyClass === "PicRandSaveImage");
        for (const node of nodes) {
            const widget = (node.widgets || []).find((w) => w.name === "picrand_folder");
            if (widget && widget.options) {
                widget.options.values = choices;
                if (!choices.includes(widget.value)) {
                    widget.value = choices[0];
                }
            }
        }
        app.graph?.setDirtyCanvas(true, true);
    } catch (err) {
        console.warn("[ComfyUI-PicRand-Sync] Failed to refresh folders:", err);
    }
}

function escapeHtml(str) {
    return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
}

function openStatusDialog() {
    const existing = document.getElementById("picrand-sync-modal");
    if (existing) existing.remove();

    const overlay = document.createElement("div");
    overlay.id = "picrand-sync-modal";
    overlay.style.cssText = `
        position: fixed; inset: 0; z-index: 10000;
        background: rgba(0, 0, 0, 0.58);
        display: flex; align-items: center; justify-content: center;
        font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    `;

    const card = document.createElement("div");
    card.style.cssText = `
        width: min(680px, 92vw); max-height: 85vh; overflow-y: auto;
        background: #1e1f24; color: #e8eaed; border: 1px solid #383b44;
        border-radius: 12px; padding: 20px 22px; box-shadow: 0 18px 48px rgba(0,0,0,0.45);
        font-size: 13px; line-height: 1.5;
    `;

    card.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:14px;">
            <div style="font-size:16px;font-weight:600;">PicRand Sync 状态与配对</div>
            <button id="pr-close" style="background:#2d3038;color:#e8eaed;border:1px solid #444854;border-radius:6px;padding:4px 10px;cursor:pointer;">关闭</button>
        </div>
        <div id="pr-status-box" style="background:#16171b;border:1px solid #2d3038;border-radius:8px;padding:12px;margin-bottom:14px;">
            正在检测 PicRand 状态...
        </div>
        <div style="background:#16171b;border:1px solid #2d3038;border-radius:8px;padding:12px;margin-bottom:14px;">
            <div style="font-weight:600;margin-bottom:6px;">可选：PicRand 本地 API 配对（8 位连接码）</div>
            <div style="color:#9aa0a6;font-size:12px;margin-bottom:8px;">
                不配对也能通过直写 picrand.db 全自动写入描述；配对后使用「保存到 PicRand」节点可让打开的 PicRand 界面秒刷新。
                在 PicRand 设置 → 网页采集插件 中可查看 8 位连接码。
            </div>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                <input id="pr-pair-code" type="text" maxlength="8" placeholder="输入 8 位连接码"
                    style="flex:1;min-width:160px;background:#101114;color:#fff;border:1px solid #444854;border-radius:6px;padding:6px 10px;" />
                <button id="pr-pair-btn" style="background:#3b82f6;color:#fff;border:none;border-radius:6px;padding:6px 14px;cursor:pointer;font-weight:500;">配对</button>
                <button id="pr-unpair-btn" style="background:#2d3038;color:#e8eaed;border:1px solid #444854;border-radius:6px;padding:6px 12px;cursor:pointer;">清除配对</button>
                <button id="pr-refresh-btn" style="background:#2d3038;color:#e8eaed;border:1px solid #444854;border-radius:6px;padding:6px 12px;cursor:pointer;">刷新状态</button>
            </div>
            <div id="pr-pair-msg" style="margin-top:8px;font-size:12px;"></div>
        </div>
        <div style="background:#16171b;border:1px solid #2d3038;border-radius:8px;padding:12px;margin-bottom:14px;">
            <div style="font-weight:600;margin-bottom:6px;">已识别的 PicRand 图库文件夹</div>
            <div id="pr-folders-box" style="font-size:12px;color:#c4c7cc;max-height:140px;overflow-y:auto;">加载中...</div>
        </div>
        <div style="background:#16171b;border:1px solid #2d3038;border-radius:8px;padding:12px;">
            <div style="font-weight:600;margin-bottom:6px;">最近同步记录</div>
            <div id="pr-history-box" style="font-size:12px;color:#c4c7cc;max-height:160px;overflow-y:auto;">加载中...</div>
        </div>
    `;

    overlay.appendChild(card);
    document.body.appendChild(overlay);

    const close = () => overlay.remove();
    overlay.addEventListener("click", (e) => {
        if (e.target === overlay) close();
    });
    card.querySelector("#pr-close").addEventListener("click", close);

    const statusBox = card.querySelector("#pr-status-box");
    const foldersBox = card.querySelector("#pr-folders-box");
    const historyBox = card.querySelector("#pr-history-box");
    const pairMsg = card.querySelector("#pr-pair-msg");
    const pairInput = card.querySelector("#pr-pair-code");

    async function loadStatus() {
        try {
            const st = await fetchJson("/status");
            const dbBadge = st.db_exists
                ? `<span style="color:#4ade80;">已连接</span>`
                : `<span style="color:#f87171;">未找到</span>`;
            const apiInfo = st.api || {};
            let apiBadge = `<span style="color:#9aa0a6;">PicRand 未运行</span>`;
            if (apiInfo.running) {
                apiBadge = apiInfo.authorized
                    ? `<span style="color:#4ade80;">在线且已配对 (端口 ${apiInfo.port})</span>`
                    : apiInfo.paired
                      ? `<span style="color:#fbbf24;">在线但配对已失效，请重新配对</span>`
                      : `<span style="color:#60a5fa;">在线，未配对 (端口 ${apiInfo.port})</span>`;
            }

            statusBox.innerHTML = `
                <div><b>后台自动同步：</b>${st.auto_sync_enabled ? '<span style="color:#4ade80;">已开启</span>' : '<span style="color:#9aa0a6;">已关闭</span>'}</div>
                <div><b>PicRand 数据库：</b>${dbBadge} <span style="color:#9aa0a6;word-break:break-all;">(${escapeHtml(st.db_path)})</span></div>
                <div><b>PicRand 本地 API：</b>${apiBadge}</div>
            `;

            if (Array.isArray(st.folders) && st.folders.length) {
                foldersBox.innerHTML = st.folders
                    .map(
                        (f) =>
                            `<div style="padding:3px 0;border-bottom:1px solid #24262d;"><b>[${f.id}] ${escapeHtml(f.name)}</b> <span style="color:#8f959e;">(${f.image_count} 张)</span><div style="color:#7f8590;word-break:break-all;">${escapeHtml(f.path)}</div></div>`
                    )
                    .join("");
            } else {
                foldersBox.innerHTML = `<div style="color:#9aa0a6;">暂未读取到 PicRand 文件夹</div>`;
            }

            if (Array.isArray(st.history) && st.history.length) {
                historyBox.innerHTML = st.history
                    .map((h) => {
                        const color = h.status === "ok" ? "#4ade80" : h.status === "warn" ? "#fbbf24" : "#f87171";
                        const detail = h.error
                            ? `<span style="color:#f87171;">${escapeHtml(h.error)}</span>`
                            : `<span style="color:#9aa0a6;">${escapeHtml(h.description_preview || "")}</span>`;
                        return `<div style="padding:4px 0;border-bottom:1px solid #24262d;">
                            <span style="color:#7f8590;">[${escapeHtml(h.timestamp)}]</span>
                            <span style="color:${color};">[${escapeHtml(h.source)}/${escapeHtml(h.mode || h.status)}]</span>
                            <b>${escapeHtml(h.file)}</b>
                            <div style="margin-top:2px;">${detail}</div>
                        </div>`;
                    })
                    .join("");
            } else {
                historyBox.innerHTML = `<div style="color:#9aa0a6;">本次启动后还没有同步记录</div>`;
            }
        } catch (err) {
            statusBox.innerHTML = `<span style="color:#f87171;">获取状态失败：${escapeHtml(err.message)}</span>`;
        }
    }

    card.querySelector("#pr-pair-btn").addEventListener("click", async () => {
        pairMsg.style.color = "#9aa0a6";
        pairMsg.textContent = "正在配对...";
        try {
            const res = await fetchJson("/pair", {
                method: "POST",
                body: JSON.stringify({ code: pairInput.value.trim() }),
            });
            pairMsg.style.color = "#4ade80";
            pairMsg.textContent = `配对成功！已连接 PicRand 本地端口 ${res.port}。`;
            pairInput.value = "";
            await loadStatus();
            await refreshFolderWidgets();
        } catch (err) {
            pairMsg.style.color = "#f87171";
            pairMsg.textContent = `配对失败：${err.message}`;
        }
    });

    card.querySelector("#pr-unpair-btn").addEventListener("click", async () => {
        await patchBackendConfig({ clear_api_token: true });
        pairMsg.style.color = "#fbbf24";
        pairMsg.textContent = "已清除本地 API 配对（仍可通过直写数据库同步）。";
        await loadStatus();
    });

    card.querySelector("#pr-refresh-btn").addEventListener("click", async () => {
        await loadStatus();
        await refreshFolderWidgets();
    });

    void loadStatus();
}

app.registerExtension({
    name: "ComfyUI.PicRandSync",
    commands: [
        {
            id: "PicRandSync.OpenPanel",
            label: "PicRand Sync: 状态与配对面板",
            function: () => openStatusDialog(),
        },
    ],
    settings: [
        {
            id: "PicRandSync.AutoSync",
            name: "PicRand: 启用后台自动同步（旧工作流免改节点）",
            category: ["PicRand Sync", "Auto Sync"],
            type: "boolean",
            defaultValue: true,
            tooltip: "跑图完成后，若图片保存在 PicRand 已索引的文件夹内，自动提取正向提示词写入 PicRand 描述",
            onChange: (val) => void patchBackendConfig({ auto_sync_enabled: !!val }),
        },
        {
            id: "PicRandSync.OverwriteDescription",
            name: "PicRand: 自动同步时覆盖已有描述",
            category: ["PicRand Sync", "Auto Sync"],
            type: "boolean",
            defaultValue: false,
            tooltip: "默认关闭，防止覆盖你手动编辑过的 PicRand 描述",
            onChange: (val) => void patchBackendConfig({ overwrite_existing_description: !!val }),
        },
        {
            id: "PicRandSync.PreferAPI",
            name: "PicRand: 专用节点优先使用本地 API 实时推送",
            category: ["PicRand Sync", "Connection"],
            type: "boolean",
            defaultValue: true,
            tooltip: "已配对且 PicRand 正在运行时通过官方接口推送并秒刷新界面；离线时自动回退到本地落盘 + 直写数据库",
            onChange: (val) => void patchBackendConfig({ prefer_api: !!val }),
        },
        {
            id: "PicRandSync.DbPath",
            name: "PicRand: 自定义 picrand.db 路径（留空自动识别）",
            category: ["PicRand Sync", "Connection"],
            type: "text",
            defaultValue: "",
            tooltip: "留空自动使用 %APPDATA%\\PicRand\\picrand.db",
            onChange: (val) => void patchBackendConfig({ db_path: String(val || "").trim() }),
        },
    ],

    async setup() {
        // Hydrate backend config into ComfyUI settings if available
        try {
            const cfg = await fetchJson("/config");
            if (app.extensionManager?.setting?.set) {
                // Keep backend as source of truth without triggering noisy loops
            }
            console.log(
                `[ComfyUI-PicRand-Sync] Ready | auto_sync=${cfg.auto_sync_enabled} | db=${cfg.db_exists ? "OK" : "MISSING"} | api_paired=${cfg.api_paired}`
            );
        } catch (err) {
            console.warn("[ComfyUI-PicRand-Sync] Init status check failed:", err);
        }

        // Add canvas context menu entry for opening the status/pairing dialog anytime
        const origGetCanvasMenuOptions = LGraphCanvas.prototype.getCanvasMenuOptions;
        if (origGetCanvasMenuOptions && !origGetCanvasMenuOptions._picrandWrapped) {
            LGraphCanvas.prototype.getCanvasMenuOptions = function (...args) {
                const options = origGetCanvasMenuOptions.apply(this, args) || [];
                options.push(null, {
                    content: "PicRand Sync: 状态与配对面板",
                    callback: () => openStatusDialog(),
                });
                return options;
            };
            LGraphCanvas.prototype.getCanvasMenuOptions._picrandWrapped = true;
        }
    },

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "PicRandSaveImage") return;

        const origCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const r = origCreated ? origCreated.apply(this, arguments) : undefined;
            this.addWidget("button", "🔄 刷新 PicRand 文件夹 / 状态面板", null, () => {
                void refreshFolderWidgets(this);
                openStatusDialog();
            });
            return r;
        };

        const origMenu = nodeType.prototype.getExtraMenuOptions;
        nodeType.prototype.getExtraMenuOptions = function (canvas, options) {
            if (origMenu) origMenu.apply(this, arguments);
            options.push(
                null,
                {
                    content: "PicRand: 刷新图库文件夹列表",
                    callback: () => void refreshFolderWidgets(this),
                },
                {
                    content: "PicRand: 打开状态与配对面板",
                    callback: () => openStatusDialog(),
                }
            );
        };
    },
});
