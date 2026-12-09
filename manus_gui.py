import os
import sys
import sqlite3
import threading
import subprocess
import requests
import customtkinter as ctk
from tkinter import messagebox

# تحديد مجلد التطبيق الحقيقي (يعمل بدقة سواء كـ .py أو بعد التحويل إلى .exe)
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# إعدادات التحديثات والإشعارات عن بُعد (ضع رابط ملف update.json الخاص بك على GitHub)
CURRENT_VERSION = "1.0"
UPDATE_JSON_URL = "https://raw.githubusercontent.com/USERNAME/REPO/main/update.json"

import manus_agent as agent

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


class NightmaresApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"Nightmares Agent v{CURRENT_VERSION} — الوكيل الذكي المستقل")
        self.geometry("1140x710")
        self.minsize(940, 600)

        self.telegram_thread = None
        self.telegram_running = False
        self.pending_approval_task_id = None
        self.latest_update = None

        # تهيئة مجلدات وقاعدة بيانات المحرك
        os.makedirs(agent.WORKSPACE_DIR, exist_ok=True)
        os.makedirs(agent.INBOX_DIR, exist_ok=True)
        os.makedirs(agent.QUARANTINE_DIR, exist_ok=True)
        agent.ensure_runtime_helper()
        agent.init_db()
        agent.mark_all_running_paused()
        self._load_saved_credentials()

        # ربط مخرجات المحرك بواجهة التطبيق + تيليغرام
        self._orig_send_telegram = agent.send_telegram
        agent.send_telegram = self._bridged_send_telegram

        # تشغيل مراقب الشبكة في الخلفية
        threading.Thread(target=agent.monitor_network, daemon=True).start()

        self._build_ui()
        self._refresh_status_labels()
        self._check_ollama_async()
        self._check_for_updates_async()

        self.append_chat(
            "النظام",
            f"✅ أهلاً بك في Nightmares Agent (الإصدار {CURRENT_VERSION})!\n"
            "• يمكنك الدردشة وتنفيذ المهام محلياً مباشرة من هنا.\n"
            "• لربط البوت بتيليغرام أو استخدام Gemini السحابي، اضغط على زر «🔗 ربط تيليغرام / API».",
        )

    # ===================== تحميل بيانات الربط =====================
    def _load_saved_credentials(self):
        saved_chat = agent.get_setting("custom_chat_id", "")
        saved_token = agent.get_setting("custom_bot_token", "")
        saved_gemini = agent.get_setting("custom_gemini_key", "")
        if saved_chat:
            agent.CHAT_ID = saved_chat
        if saved_token:
            agent.BOT_TOKEN = saved_token
        if saved_gemini:
            agent.GEMINI_API_KEYS = [saved_gemini]

    # ===================== جسر الرسائل =====================
    def _bridged_send_telegram(self, text, reply_markup=None):
        self.after(0, lambda t=text, rm=reply_markup: self._handle_agent_message(t, rm))
        if self.telegram_running and agent.BOT_TOKEN and "ضع_توكن" not in agent.BOT_TOKEN and agent.CHAT_ID and "ضع_رقم" not in str(agent.CHAT_ID):
            try:
                return self._orig_send_telegram(text, reply_markup=reply_markup)
            except Exception:
                return False
        return True

    def _handle_agent_message(self, text, reply_markup):
        self.append_chat("Nightmares", text)
        self._refresh_status_labels()
        if reply_markup and "inline_keyboard" in reply_markup:
            for row in reply_markup["inline_keyboard"]:
                for btn in row:
                    cb = btn.get("callback_data", "")
                    if cb.startswith("approve:"):
                        self.pending_approval_task_id = cb.split(":", 1)[1]
                        self._show_approval_bar(True)
                        return

    # ===================== بناء الواجهة =====================
    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=0)
        self.grid_rowconfigure(0, weight=1)

        # ---- القسم الأيسر: شاشة الدردشة ----
        chat_frame = ctk.CTkFrame(self, corner_radius=12)
        chat_frame.grid(row=0, column=0, sticky="nsew", padx=(12, 6), pady=12)
        chat_frame.grid_rowconfigure(1, weight=1)
        chat_frame.grid_columnconfigure(0, weight=1)

        # الشريط العلوي (الحالة + زر الإشعارات والتحديثات)
        top_bar = ctk.CTkFrame(chat_frame, height=46, corner_radius=8)
        top_bar.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 6))

        self.status_lbl = ctk.CTkLabel(top_bar, text="جارٍ الفحص...", font=ctk.CTkFont(size=13, weight="bold"))
        self.status_lbl.pack(side="right", padx=12, pady=8)

        self.notif_btn = ctk.CTkButton(
            top_bar, text="🔔 الإشعارات", width=115, height=30,
            fg_color="#34495e", hover_color="#2c3e50", command=self.open_notifications_dialog
        )
        self.notif_btn.pack(side="left", padx=(10, 4), pady=7)

        self.ollama_lbl = ctk.CTkLabel(top_bar, text="Ollama: ...", font=ctk.CTkFont(size=12))
        self.ollama_lbl.pack(side="left", padx=8, pady=8)

        # صندوق المحادثة
        self.chat_box = ctk.CTkTextbox(chat_frame, wrap="word", font=ctk.CTkFont(size=14), state="disabled")
        self.chat_box.grid(row=1, column=0, sticky="nsew", padx=10, pady=6)

        # شريط موافقة فلتر الأمان
        self.approval_bar = ctk.CTkFrame(chat_frame, fg_color="#3b2618", corner_radius=8)
        ctk.CTkLabel(
            self.approval_bar,
            text="🛡️ فلتر الأمان ينتظر قرارك على الأمر الحساس:",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(side="right", padx=12, pady=8)
        ctk.CTkButton(
            self.approval_bar, text="✅ موافق (نفّذ)", fg_color="#1f8b4c", hover_color="#166b3a",
            width=120, command=lambda: self._decide_approval("approve")
        ).pack(side="left", padx=6, pady=6)
        ctk.CTkButton(
            self.approval_bar, text="❌ رفض (إلغاء)", fg_color="#b33939", hover_color="#8a2828",
            width=120, command=lambda: self._decide_approval("reject")
        ).pack(side="left", padx=6, pady=6)

        # شريط الإدخال
        input_frame = ctk.CTkFrame(chat_frame, fg_color="transparent")
        input_frame.grid(row=3, column=0, sticky="ew", padx=10, pady=(4, 10))
        input_frame.grid_columnconfigure(0, weight=1)

        self.entry = ctk.CTkEntry(
            input_frame, placeholder_text="اكتب أمرك أو رسالتك هنا...", height=42, font=ctk.CTkFont(size=14)
        )
        self.entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.entry.bind("<Return>", lambda e: self.on_send())

        self.send_btn = ctk.CTkButton(
            input_frame, text="إرسال ◀", width=105, height=42, font=ctk.CTkFont(size=14, weight="bold"), command=self.on_send
        )
        self.send_btn.grid(row=0, column=1)

        # ---- القسم الأيمن: لوحة help التفاعلية ----
        sidebar = ctk.CTkScrollableFrame(self, width=290, corner_radius=12, label_text="🛡️ لوحة التحكم (Help)")
        sidebar.grid(row=0, column=1, sticky="nsew", padx=(6, 12), pady=12)

        ctk.CTkButton(
            sidebar, text="🔗 ربط تيليغرام / API", fg_color="#2980b9", hover_color="#1f6391",
            height=38, font=ctk.CTkFont(size=13, weight="bold"), command=self.open_link_dialog
        ).pack(fill="x", padx=6, pady=(6, 4))

        self.tg_toggle_btn = ctk.CTkButton(
            sidebar, text="▶️ تشغيل بوت تيليغرام", fg_color="#27ae60", hover_color="#1e8449",
            height=34, command=self.toggle_telegram_bot
        )
        self.tg_toggle_btn.pack(fill="x", padx=6, pady=(2, 10))

        ctk.CTkLabel(sidebar, text="العقل النشط:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="e", padx=8)
        prov_row = ctk.CTkFrame(sidebar, fg_color="transparent")
        prov_row.pack(fill="x", padx=4, pady=4)
        ctk.CTkButton(prov_row, text="🧠 محلي", width=125, command=lambda: self._switch_provider("ollama")).pack(side="right", padx=3)
        ctk.CTkButton(prov_row, text="⚡ سحابي", width=125, command=lambda: self._switch_provider("gemini")).pack(side="left", padx=3)

        ctk.CTkLabel(sidebar, text="وضع التنفيذ:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="e", padx=8, pady=(8, 0))
        mode_row = ctk.CTkFrame(sidebar, fg_color="transparent")
        mode_row.pack(fill="x", padx=4, pady=4)
        ctk.CTkButton(mode_row, text="🖥️ مباشر", width=125, command=lambda: self._switch_exec_mode("direct")).pack(side="right", padx=3)
        ctk.CTkButton(mode_row, text="🔇 سيلونس", width=125, command=lambda: self._switch_exec_mode("silent")).pack(side="left", padx=3)

        ctk.CTkLabel(sidebar, text="استعراض الذاكرة والأمان:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="e", padx=8, pady=(10, 2))
        self.btn_whitelist = ctk.CTkButton(sidebar, text="✅ القائمة البيضاء", fg_color="#2f3640", command=self.show_whitelist)
        self.btn_whitelist.pack(fill="x", padx=6, pady=3)
        self.btn_quarantine = ctk.CTkButton(sidebar, text="🔒 الحجر", fg_color="#2f3640", command=self.show_quarantine)
        self.btn_quarantine.pack(fill="x", padx=6, pady=3)
        self.btn_messages = ctk.CTkButton(sidebar, text="💬 الرسائل", fg_color="#2f3640", command=self.show_messages)
        self.btn_messages.pack(fill="x", padx=6, pady=3)
        self.btn_tasks = ctk.CTkButton(sidebar, text="📋 المهام", fg_color="#2f3640", command=self.show_tasks)
        self.btn_tasks.pack(fill="x", padx=6, pady=3)
        self.btn_skills = ctk.CTkButton(sidebar, text="🧠 المهارات", fg_color="#2f3640", command=self.show_skills)
        self.btn_skills.pack(fill="x", padx=6, pady=3)

        ctk.CTkLabel(sidebar, text="أوامر التحكم:", font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="e", padx=8, pady=(10, 2))
        ctk.CTkButton(sidebar, text="⏹️ إيقاف المهمة الجارية", fg_color="#c0392b", hover_color="#962d22", command=self.stop_task).pack(fill="x", padx=6, pady=3)
        ctk.CTkButton(sidebar, text="🧹 مسح ذاكرة الدردشة", fg_color="#7f8c8d", hover_color="#636e72", command=self.clear_memory).pack(fill="x", padx=6, pady=3)
        ctk.CTkButton(sidebar, text="🔄 تحديث الإحصائيات", fg_color="#34495e", command=self._refresh_status_labels).pack(fill="x", padx=6, pady=3)

    # ===================== نظام الإشعارات والتحديث عن بُعد =====================
    def _check_for_updates_async(self):
        if "USERNAME/REPO" in UPDATE_JSON_URL:
            return
        def _worker():
            try:
                r = requests.get(UPDATE_JSON_URL, timeout=6)
                if r.status_code == 200:
                    data = r.json()
                    self.latest_update = data
                    if data.get("version") and data.get("version") != CURRENT_VERSION:
                        self.after(0, lambda: self.notif_btn.configure(text="🔔 تحديث جديد (1)", fg_color="#c0392b", hover_color="#962d22"))
                    elif data.get("message"):
                        self.after(0, lambda: self.notif_btn.configure(text="🔔 إشعار (1)", fg_color="#d35400", hover_color="#a04000"))
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    def open_notifications_dialog(self):
        win = ctk.CTkToplevel(self)
        win.title("🔔 الإشعارات والتحديثات")
        win.geometry("460x300")
        win.grab_set()

        data = self.latest_update
        if not data:
            ctk.CTkLabel(win, text="لا توجد إشعارات أو تحديثات جديدة حالياً.", font=ctk.CTkFont(size=14)).pack(pady=80)
            ctk.CTkButton(win, text="🔄 فحص الآن", command=lambda: [self._check_for_updates_async(), win.destroy()]).pack()
            return

        title = data.get("title", "إشعار من المطوّر")
        ver = data.get("version", CURRENT_VERSION)
        ctk.CTkLabel(win, text=f"{title} (v{ver})", font=ctk.CTkFont(size=15, weight="bold")).pack(pady=(16, 8))

        msg_box = ctk.CTkTextbox(win, height=120, width=420, wrap="word", font=ctk.CTkFont(size=13))
        msg_box.insert("1.0", data.get("message", ""))
        msg_box.configure(state="disabled")
        msg_box.pack(padx=20, pady=6)

        def apply_update():
            url = data.get("agent_url", "")
            if not url:
                return
            try:
                r = requests.get(url, timeout=25)
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code}")
                target = os.path.join(BASE_DIR, "manus_agent.py")
                with open(target, "w", encoding="utf-8") as f:
                    f.write(r.text)
                messagebox.showinfo("تم التحديث", "✅ تم تحديث محرك البايثون بنجاح! سيتم إعادة تشغيل التطبيق الآن.")
                win.destroy()
                subprocess.Popen([sys.executable] + sys.argv)
                self.destroy()
            except Exception as e:
                messagebox.showerror("خطأ", f"فشل تحميل التحديث:\n{e}")

        if data.get("version") != CURRENT_VERSION and data.get("agent_url"):
            ctk.CTkButton(
                win, text="⬇️ تحميل وتثبيت التحديث الآن", fg_color="#27ae60", hover_color="#1e8449",
                height=38, font=ctk.CTkFont(size=13, weight="bold"), command=apply_update
            ).pack(pady=14)

    # ===================== وظائف الدردشة والأمان =====================
    def append_chat(self, sender, message):
        self.chat_box.configure(state="normal")
        self.chat_box.insert("end", f"\n【 {sender} 】\n{message}\n" + ("─" * 55) + "\n")
        self.chat_box.see("end")
        self.chat_box.configure(state="disabled")

    def on_send(self):
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, "end")
        self.append_chat("أنت", text)
        threading.Thread(target=agent.start_or_resume_task, args=(text,), daemon=True).start()

    def _show_approval_bar(self, show):
        if show:
            self.approval_bar.grid(row=2, column=0, sticky="ew", padx=10, pady=4)
        else:
            self.approval_bar.grid_forget()

    def _decide_approval(self, decision):
        tid = self.pending_approval_task_id
        self.pending_approval_task_id = None
        self._show_approval_bar(False)
        threading.Thread(target=agent.resume_approval_decision, args=(decision, tid), daemon=True).start()

    # ===================== أزرار لوحة help =====================
    def _refresh_status_labels(self):
        prov = agent.get_active_provider()
        mode = agent.get_exec_mode()
        prov_txt = f"🧠 محلي ({agent.OLLAMA_MODEL})" if prov == "ollama" else f"⚡ سحابي ({agent.GEMINI_MODEL})"
        mode_txt = "🔇 سيلونس" if mode == "silent" else "🖥️ مباشر"
        tg_txt = "متصل ✅" if self.telegram_running else "متوقف ⚪"
        self.status_lbl.configure(text=f"{prov_txt}  |  {mode_txt}  |  تيليغرام: {tg_txt}")

        msg_c, task_c, skill_c, _ = agent.get_db_stats()
        self.btn_whitelist.configure(text=f"✅ القائمة البيضاء ({len(agent.whitelist)})")
        self.btn_quarantine.configure(text=f"🔒 الحجر ({len(agent.get_quarantine_files())})")
        self.btn_messages.configure(text=f"💬 الرسائل ({msg_c})")
        self.btn_tasks.configure(text=f"📋 المهام ({task_c})")
        self.btn_skills.configure(text=f"🧠 المهارات ({skill_c})")

    def _check_ollama_async(self):
        def _worker():
            try:
                r = requests.get(f"{agent.OLLAMA_URL}/api/tags", timeout=3)
                if r.status_code == 200:
                    models = [m.get("name", "") for m in r.json().get("models", [])]
                    txt = f"Ollama: شغّال ✅ ({len(models)})"
                else:
                    txt = "Ollama: غير متصل ⚠️"
            except Exception:
                txt = "Ollama: غير مشغّل ⚠️"
            self.after(0, lambda: self.ollama_lbl.configure(text=txt))
        threading.Thread(target=_worker, daemon=True).start()

    def _switch_provider(self, prov):
        if prov == "gemini" and not agent._get_valid_gemini_keys():
            messagebox.showwarning("تنبيه", "أضف مفتاح Gemini API أولاً من زر «🔗 ربط تيليغرام / API».")
            return
        agent.set_active_provider(prov)
        self._refresh_status_labels()
        self.append_chat("النظام", f"تم التبديل إلى الوضع {'المحلي' if prov == 'ollama' else 'السحابي'}.")

    def _switch_exec_mode(self, mode):
        agent.set_exec_mode(mode)
        self._refresh_status_labels()
        self.append_chat("النظام", "🔇 تم تفعيل الوضع الصامت (سيلونس)." if mode == "silent" else "🖥️ تم تفعيل الوضع المباشر.")

    def show_whitelist(self):
        items = sorted(agent.whitelist)
        self.append_chat("القائمة البيضاء", "\n".join(f"• {x}" for x in items) if items else "فارغة.")

    def show_quarantine(self):
        files = agent.get_quarantine_files()
        self.append_chat("الحجر", "\n".join(f"• {f}" for f in files) if files else "لا توجد ملفات محجورة.")

    def show_messages(self):
        with agent.db_lock:
            conn = sqlite3.connect(agent.STATE_DB)
            rows = conn.execute("SELECT timestamp, role, content FROM memory ORDER BY id DESC LIMIT 15").fetchall()
            conn.close()
        if not rows:
            self.append_chat("الرسائل", "لا توجد رسائل محفوظة.")
            return
        lines = [f"{'👤' if r == 'user' else '🤖'} [{ts[5:16]}] {c.replace(chr(10), ' ')[:110]}" for ts, r, c in reversed(rows)]
        self.append_chat("آخر 15 رسالة", "\n".join(lines))

    def show_tasks(self):
        with agent.db_lock:
            conn = sqlite3.connect(agent.STATE_DB)
            rows = conn.execute("SELECT status, goal, step_count, updated_at FROM tasks ORDER BY updated_at DESC LIMIT 15").fetchall()
            conn.close()
        if not rows:
            self.append_chat("المهام", "لا توجد مهام مسجلة.")
            return
        lines = [f"• [{st}] ({steps} خطوة) {g[:60]} — {ts[5:16]}" for st, g, steps, ts in rows]
        self.append_chat("آخر 15 مهمة", "\n".join(lines))

    def show_skills(self):
        with agent.db_lock:
            conn = sqlite3.connect(agent.STATE_DB)
            rows = conn.execute("SELECT id, goal, created_at FROM skills ORDER BY id DESC LIMIT 15").fetchall()
            conn.close()
        if not rows:
            self.append_chat("المهارات", "لا توجد مهارات محفوظة بعد.")
            return
        lines = [f"• #{sid}: {g[:70]} ({ts[5:16]})" for sid, g, ts in rows]
        self.append_chat("آخر 15 مهارة", "\n".join(lines))

    def stop_task(self):
        if agent.current_task_thread and agent.current_task_thread.is_alive():
            agent.task_cancel_event.set()
            self.append_chat("النظام", "⏹️ تم إرسال إشارة إيقاف المهمة الجارية.")
        else:
            p = agent.get_latest_active_task()
            if p:
                agent.save_task_checkpoint(p["id"], p["goal"], "cancelled", p["step_count"], p["messages"])
                self.append_chat("النظام", "⏹️ تم إلغاء المهمة المعلّقة.")
            else:
                self.append_chat("النظام", "ℹ️ لا توجد مهمة قيد التشغيل حالياً.")

    def clear_memory(self):
        agent.clear_memory_db()
        self._refresh_status_labels()
        self.append_chat("النظام", "🧹 تم مسح ذاكرة الدردشة بنجاح.")

    # ===================== نافذة ربط تيليغرام و API =====================
    def open_link_dialog(self):
        win = ctk.CTkToplevel(self)
        win.title("🔗 ربط تيليغرام وإعدادات API")
        win.geometry("460x350")
        win.grab_set()

        ctk.CTkLabel(win, text="رقم المعرّف (Telegram Chat ID):", font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="e", padx=20, pady=(18, 4))
        chat_entry = ctk.CTkEntry(win, width=420)
        chat_entry.insert(0, str(agent.CHAT_ID) if "ضع_رقم" not in str(agent.CHAT_ID) else "")
        chat_entry.pack(padx=20)

        ctk.CTkLabel(win, text="توكن البوت (اتركه كما هو لبوتك الافتراضي أو ضع توكن آخر):", font=ctk.CTkFont(size=12)).pack(anchor="e", padx=20, pady=(12, 4))
        token_entry = ctk.CTkEntry(win, width=420, show="*")
        token_entry.insert(0, agent.BOT_TOKEN if "ضع_توكن" not in agent.BOT_TOKEN else "")
        token_entry.pack(padx=20)

        ctk.CTkLabel(win, text="مفتاح Gemini API (للوضع السحابي المتطور):", font=ctk.CTkFont(size=12)).pack(anchor="e", padx=20, pady=(12, 4))
        gemini_entry = ctk.CTkEntry(win, width=420, show="*")
        valid_keys = agent._get_valid_gemini_keys()
        if valid_keys:
            gemini_entry.insert(0, valid_keys[0])
        gemini_entry.pack(padx=20)

        def save_and_close():
            cid = chat_entry.get().strip()
            tok = token_entry.get().strip()
            gkey = gemini_entry.get().strip()
            if cid:
                agent.CHAT_ID = cid
                agent.set_setting("custom_chat_id", cid)
            if tok:
                agent.BOT_TOKEN = tok
                agent.set_setting("custom_bot_token", tok)
            if gkey:
                agent.GEMINI_API_KEYS = [gkey]
                agent.set_setting("custom_gemini_key", gkey)
            self._refresh_status_labels()
            self.append_chat("النظام", "✅ تم حفظ إعدادات الربط بنجاح.")
            win.destroy()

        ctk.CTkButton(win, text="💾 حفظ الإعدادات", height=38, command=save_and_close).pack(pady=22)

    def toggle_telegram_bot(self):
        if self.telegram_running:
            messagebox.showinfo("تيليغرام", "بوت تيليغرام يعمل بالفعل في الخلفية.")
            return
        if not agent.BOT_TOKEN or "ضع_توكن" in agent.BOT_TOKEN or not agent.CHAT_ID or "ضع_رقم" in str(agent.CHAT_ID):
            messagebox.showwarning("تنبيه", "أدخل رقم Chat ID (والتوكن) أولاً من زر «🔗 ربط تيليغرام / API».")
            return
        self.telegram_running = True
        self.tg_toggle_btn.configure(text="✅ بوت تيليغرام متصل", fg_color="#1e8449")
        self.telegram_thread = threading.Thread(target=agent.listen_telegram, daemon=True)
        self.telegram_thread.start()
        self._refresh_status_labels()
        self.append_chat("النظام", f"🔗 تم تشغيل ربط تيليغرام على المعرّف: {agent.CHAT_ID}")


if __name__ == "__main__":
    app = NightmaresApp()
    app.mainloop()