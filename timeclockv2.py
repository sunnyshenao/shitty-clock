"""Low-overhead timeclock. One row per session in timeclock.csv."""
import csv
import json
import os
import sys
import tkinter as tk
from collections import deque
from datetime import datetime, timedelta
from math import cos, pi, sin
from tkinter import messagebox

HERE = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
        else os.path.dirname(os.path.abspath(__file__)))
LOG_FILE = os.path.join(HERE, "timeclock.csv")
STATE_FILE = os.path.join(HERE, ".timeclock_state.json")
FMT = "%Y-%m-%d %H:%M:%S"
HEARTBEAT_MS = 5 * 60_000
HISTORY_LIMIT = 8
BLOCK_GAP = timedelta(hours=1)
CLOCKED_OUT_FLASH_MS = 700
IN_FG, IN_BG = "#00ff00", "black"
OUT_FG, OUT_BG = "black", "red"
TAU = 2 * pi


def save_state(start, last_seen):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"start": start.strftime(FMT),
                   "last_seen": last_seen.strftime(FMT)}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE_FILE)


def load_state():
    try:
        with open(STATE_FILE) as f:
            data = json.load(f)
        return (datetime.fromisoformat(data["start"]),
                datetime.fromisoformat(data["last_seen"]))
    except (FileNotFoundError, KeyError, ValueError):
        return None


def clear_state():
    try:
        os.remove(STATE_FILE)
    except FileNotFoundError:
        pass


def log_session(start, end):
    hours = (end - start).total_seconds() / 3600
    with open(LOG_FILE, "a+", newline="") as f:
        f.seek(0, os.SEEK_END)
        writer = csv.writer(f)
        if f.tell() == 0:
            writer.writerow(["date", "clock_in", "clock_out", "hours"])
        writer.writerow([start.strftime("%Y-%m-%d"), start.strftime(FMT),
                         end.strftime(FMT), f"{hours:.3f}"])
        f.flush()
        os.fsync(f.fileno())


def load_history():
    recent = deque(maxlen=HISTORY_LIMIT)
    last_clock_in = last_clock_out = None
    block_seconds = 0
    previous_end = None
    try:
        with open(LOG_FILE, newline="") as f:
            rows = csv.reader(f)
            header = next(rows, None)
            if header is not None:
                columns = {name: index for index, name in enumerate(header)}
                in_col = columns.get("clock_in")
                out_col = columns.get("clock_out")
                if in_col is None or out_col is None:
                    return recent, None, None, 0
                for row in rows:
                    if max(in_col, out_col) >= len(row):
                        continue
                    in_value, out_value = row[in_col], row[out_col]
                    if not in_value or not out_value:
                        continue
                    start = datetime.fromisoformat(in_value)
                    end = datetime.fromisoformat(out_value)
                    if previous_end is None or start - previous_end > BLOCK_GAP:
                        block_seconds = 0
                    block_seconds += (end - start).total_seconds()
                    recent.append((start, end))
                    last_clock_in, last_clock_out = start, end
                    previous_end = end
    except FileNotFoundError:
        pass
    recent.reverse()
    return recent, last_clock_in, last_clock_out, block_seconds


def continues_block(last_clock_out, next_clock_in):
    return (last_clock_out is not None
            and next_clock_in - last_clock_out <= BLOCK_GAP)


def format_duration(total_seconds):
    seconds = int(total_seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


class TimeClock:
    def __init__(self, root):
        self.root = root
        self.start = None
        try:
            (self.recent_sessions, self.last_clock_in, self.last_clock_out,
             self.block_seconds) = load_history()
        except (OSError, ValueError) as e:
            messagebox.showerror("Can't read CSV", str(e))
            self.recent_sessions = deque(maxlen=HISTORY_LIMIT)
            self.last_clock_in = self.last_clock_out = None
            self.block_seconds = 0
        self.flash_after_id = None
        self.flash_white = False
        self.tick_after_id = None
        self.heartbeat_after_id = None
        self.heartbeat_error_shown = False

        root.title("Timeclock")
        root.geometry("300x500")
        root.resizable(False, False)
        root.attributes("-topmost", True)
        if os.name == "nt":
            root.attributes("-toolwindow", True)
        root.overrideredirect(True)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.lift()
        root.focus_force()
        self.drag_offset = None
        root.bind("<ButtonPress-1>", self.start_drag)
        root.bind("<B1-Motion>", self.drag_window)
        root.bind("<ButtonRelease-1>", self.stop_dragging)
        root.bind("<Control-c>", self.on_ctrl_c)
        root.bind("<Control-C>", self.on_ctrl_c)

        self.status_border = tk.Frame(
            root, width=280, height=90, bg="black", bd=0,
            highlightthickness=0)
        self.status_border.place(x=10, y=10, width=280, height=90)
        self.status_banner = tk.Frame(
            self.status_border, width=276, height=86, bd=0,
            highlightthickness=0)
        self.status_banner.place(x=2, y=2, width=276, height=86)
        self.status = tk.Label(
            self.status_banner, font=("Arial", 26, "bold"), anchor="center")
        self.status.place(x=2, y=8, width=272, height=36)
        self.status_detail = tk.Label(
            self.status_banner, font=("Arial", 16), anchor="center")
        self.status_detail.place(x=2, y=50, width=272, height=28)
        self.analog_clock = tk.Canvas(
            root, width=140, height=140, bg=IN_BG,
            bd=0, highlightthickness=0)
        self.draw_analog_face()
        self.history = tk.Label(root, font=("Consolas", 10), justify="left")
        self.history.place(relx=0.5, y=210, anchor="center")
        self.block_time = tk.Label(root, font=("Arial", 13, "bold"))
        self.block_time.place(relx=0.5, y=310, anchor="center")
        self.elapsed = tk.Label(root, text="00:00:00", font=("Arial", 42))
        self.elapsed.place(relx=0.5, y=375, anchor="center")
        self.btn = tk.Button(root, text="Clock In", font=("Arial", 14),
                             width=12, command=self.toggle)
        self.btn.place(relx=0.5, y=460, anchor="center")
        self.show_clocked_out()
        self.apply_theme(False)
        self.recover()

    def show_clocked_out(self):
        self.analog_clock.place_forget()
        self.status.config(text="CLOCKED OUT")
        last_in = (f"Last in: {self.last_clock_in:%d %b %H:%M:%S}"
                   if self.last_clock_in is not None else "")
        self.status_detail.config(text=last_in)
        lines = [f"{'IN':<17}OUT"]
        if self.recent_sessions:
            lines.extend(
                f"{clock_in:%Y-%m-%d %H:%M} {clock_out:%Y-%m-%d %H:%M}"
                for clock_in, clock_out in self.recent_sessions)
        else:
            lines.append("No completed sessions")
        self.history.config(text="\n".join(lines))
        self.history.place(relx=0.5, y=190, anchor="center")
        self.update_block_time()
        self.elapsed.config(text=format_duration(self.block_seconds))

    def remember_session(self, start, end):
        if not continues_block(self.last_clock_out, start):
            self.block_seconds = 0
        self.block_seconds += (end - start).total_seconds()
        self.last_clock_out = end
        self.recent_sessions.appendleft((start, end))
        self.last_clock_in = start

    def update_block_time(self, now=None):
        total = self.block_seconds
        if self.start is not None:
            if now is None:
                now = datetime.now()
            total += (now - self.start).total_seconds()
        self.block_time.config(
            text=f"Worked this block: {format_duration(total)}")

    def draw_analog_face(self):
        center = 70
        self.analog_clock.create_oval(
            5, 5, 135, 135, fill=IN_BG, outline=IN_FG, width=2)
        for mark in range(60):
            angle = mark * pi / 30
            inner = 50 if mark % 5 == 0 else 55
            x1 = center + sin(angle) * inner
            y1 = center - cos(angle) * inner
            x2 = center + sin(angle) * 59
            y2 = center - cos(angle) * 59
            self.analog_clock.create_line(
                x1, y1, x2, y2, fill=IN_FG,
                width=2 if mark % 5 == 0 else 1)
        self.hour_hand = self.analog_clock.create_line(
            center, center, center, center - 32,
            fill=IN_FG, width=4, capstyle=tk.ROUND)
        self.minute_hand = self.analog_clock.create_line(
            center, center, center, center - 46,
            fill=IN_FG, width=3, capstyle=tk.ROUND)
        self.second_hand = self.analog_clock.create_line(
            center, center, center, center - 53,
            fill=IN_FG, width=1)
        self.analog_clock.create_oval(
            center - 3, center - 3, center + 3, center + 3,
            fill=IN_FG, outline=IN_FG)
        self.update_analog_clock(datetime.now())

    def update_analog_clock(self, now):
        center = 70
        seconds = now.second
        minutes = now.minute + seconds / 60
        hours = now.hour % 12 + minutes / 60
        angle = hours * TAU / 12
        self.analog_clock.coords(
            self.hour_hand, center, center,
            center + sin(angle) * 32, center - cos(angle) * 32)
        angle = minutes * TAU / 60
        self.analog_clock.coords(
            self.minute_hand, center, center,
            center + sin(angle) * 46, center - cos(angle) * 46)
        angle = seconds * TAU / 60
        self.analog_clock.coords(
            self.second_hand, center, center,
            center + sin(angle) * 53, center - cos(angle) * 53)

    def apply_theme(self, clocked_in):
        fg, bg = (IN_FG, IN_BG) if clocked_in else (OUT_FG, OUT_BG)
        self.root.config(bg=bg)
        for widget in (self.history, self.block_time, self.elapsed):
            widget.config(fg=fg, bg=bg)
        if clocked_in:
            self.stop_clocked_out_flash()
            self.set_status_banner(IN_FG, IN_BG)
        elif self.flash_after_id is None:
            self.flash_clocked_out()

    def set_status_banner(self, fg, bg):
        self.status_banner.config(bg=bg)
        self.status.config(fg=fg, bg=bg)
        self.status_detail.config(fg=fg, bg=bg)

    def flash_clocked_out(self):
        self.flash_after_id = None
        if self.start is not None:
            return
        if self.flash_white:
            self.set_status_banner(OUT_BG, "white")
        else:
            self.set_status_banner(OUT_FG, OUT_BG)
        self.flash_white = not self.flash_white
        self.flash_after_id = self.root.after(
            CLOCKED_OUT_FLASH_MS, self.flash_clocked_out)

    def stop_clocked_out_flash(self):
        if self.flash_after_id is not None:
            self.root.after_cancel(self.flash_after_id)
            self.flash_after_id = None

    def recover(self):
        state = load_state()
        if not state:
            return
        start, last_seen = state
        yes = messagebox.askyesno(
            "Unfinished session found",
            f"You were clocked in since {start:%Y-%m-%d %H:%M:%S}.\n"
            f"Last seen running at {last_seen:%H:%M:%S}.\n\n"
            "After an unexpected exit, this checkpoint may be up to 5 minutes old.\n"
            "YES = log it, ending at the last-seen time\n"
            "NO = keep it running (resume)")
        if yes:
            try:
                log_session(start, last_seen)
                clear_state()
                self.remember_session(start, last_seen)
                self.show_clocked_out()
            except OSError as e:
                messagebox.showerror(
                    "Can't write CSV",
                    f"{e}\n\nSession kept; resuming it instead.")
                self.begin(start)
        else:
            self.begin(start)

    def begin(self, start):
        self.stop_active_timers()
        if not continues_block(self.last_clock_out, start):
            self.block_seconds = 0
        self.start = start
        save_state(start, datetime.now())
        self.history.place_forget()
        self.analog_clock.place(relx=0.5, y=195, anchor="center")
        self.status.config(text="CLOCKED IN")
        self.status_detail.config(text=f"Since: {start:%d %b %H:%M:%S}")
        self.apply_theme(True)
        self.btn.config(text="Clock Out")
        self.tick()
        self.heartbeat_after_id = self.root.after(
            HEARTBEAT_MS, self.heartbeat)

    def toggle(self):
        if self.start is None:
            self.begin(datetime.now())
            return
        end = datetime.now()
        try:
            log_session(self.start, end)
        except OSError as e:
            messagebox.showerror(
                "Can't write CSV",
                f"{e}\n\nIs timeclock.csv open in Excel? Close it and click "
                "Clock Out again. Your session is still running.")
            return
        self.remember_session(self.start, end)
        self.stop_active_timers()
        clear_state()
        self.start = None
        self.show_clocked_out()
        self.apply_theme(False)
        self.btn.config(text="Clock In")

    def tick(self):
        self.tick_after_id = None
        if self.start is None:
            return
        now = datetime.now()
        elapsed = (now - self.start).total_seconds()
        self.elapsed.config(text=format_duration(elapsed))
        self.update_block_time(now)
        self.update_analog_clock(now)
        self.tick_after_id = self.root.after(1000, self.tick)

    def heartbeat(self):
        self.heartbeat_after_id = None
        if self.start is None:
            return
        try:
            save_state(self.start, datetime.now())
            self.heartbeat_error_shown = False
        except OSError as e:
            if not self.heartbeat_error_shown:
                messagebox.showerror(
                    "Can't save recovery state",
                    f"{e}\n\nThe recovery checkpoint may be stale after "
                    "an unexpected exit.")
                self.heartbeat_error_shown = True
        self.heartbeat_after_id = self.root.after(
            HEARTBEAT_MS, self.heartbeat)

    def stop_active_timers(self):
        if self.tick_after_id is not None:
            self.root.after_cancel(self.tick_after_id)
            self.tick_after_id = None
        if self.heartbeat_after_id is not None:
            self.root.after_cancel(self.heartbeat_after_id)
            self.heartbeat_after_id = None

    def start_drag(self, event):
        if event.widget is self.btn:
            self.drag_offset = None
            return
        self.drag_offset = (
            event.x_root - self.root.winfo_x(),
            event.y_root - self.root.winfo_y())

    def drag_window(self, event):
        if self.drag_offset is not None:
            x = event.x_root - self.drag_offset[0]
            y = event.y_root - self.drag_offset[1]
            self.root.geometry(f"+{x}+{y}")

    def stop_dragging(self, _event):
        if _event.num == 1:
            self.drag_offset = None

    def on_ctrl_c(self, event):
        if event.keysym.lower() == "c":
            self.quit_keep_session()
        return "break"

    def quit_keep_session(self):
        if self.start is not None:
            try:
                save_state(self.start, datetime.now())
            except OSError as e:
                messagebox.showerror(
                    "Can't save recovery state",
                    f"{e}\n\nThe timeclock will stay open so you can "
                    "retry or clock out.")
                return
            self.stop_active_timers()
        self.root.destroy()

    def on_close(self):
        if self.start is not None:
            answer = messagebox.askyesnocancel(
                "Still clocked in",
                "YES = clock out and log now\n"
                "NO = quit but keep the session running (resumes next launch)\n"
                "CANCEL = stay open")
            if answer is None:
                return
            if answer:
                self.toggle()
                if self.start is not None:
                    return
            else:
                self.quit_keep_session()
                return
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    TimeClock(root)
    root.mainloop()
