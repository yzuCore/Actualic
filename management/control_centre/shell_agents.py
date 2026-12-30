from __future__ import annotations

import os
import shutil
import subprocess
import threading

from management.control_centre.palette import DIM, RED

ANSWER_TIME = 10 * 60
AGENTS = {
    "claude": {
        "title": "Claude Code",
        "site": "https://code.claude.com",
        "ask": ["--print", "--tools", "Read,Grep,Glob", "--strict-mcp-config", "--no-session-persistence",
                "--disallowedTools", "Read(./config/.env)"],
    },
    "codex": {
        "title": "Codex",
        "site": "https://developers.openai.com/codex",
        "ask": ["exec", "--sandbox", "read-only", "--ephemeral", "--color", "never", "-"],
    },
}


class Agents:
    def add_agents(self, Command):
        for name, agent in AGENTS.items():
            self.add(Command(name, f"Open {agent['title']} here, or ask it about the code",
                             lambda args, n=name: self.agent(n, args), f"{name} [question]", "AI"))

    def agent(self, name, args):
        agent = AGENTS[name]
        if not getattr(self.backend, "agents", True):
            self.complain(f"Only the owner can use {agent['title']} here.")
            return
        program = shutil.which(name)
        if program is None:
            self.complain(f"{agent['title']} isn't installed on this PC. Get it from {agent['site']}, sign in, then try again.")
            return
        if args:
            self.ask_agent(agent, program, " ".join(args))
            return
        if self.scripts or self.in_job or self.buffers:
            self.complain(f"{agent['title']} needs the whole window, so run {name} on its own.")
            return
        opener = getattr(self.host, "open_program", None)
        if opener is None:
            self.complain(f"{agent['title']} needs a normal terminal.")
            return
        self.note(f"Opening {agent['title']} in {self.root.name}. Close it to come back.")
        problem = opener([program], self.root, agent["title"])
        if problem:
            self.complain(problem)

    def ask_agent(self, agent, program, question):
        self.note(f"Asking {agent['title']}. It can read the project but not change it. Type cancel to stop.")
        with self.lock:
            self.process = subprocess.Popen(
                [program, *agent["ask"]], cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=dict(os.environ),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        process, trouble = self.process, []
        late = threading.Timer(ANSWER_TIME, process.kill)
        late.daemon = True
        late.start()
        reader = threading.Thread(target=lambda: trouble.extend(process.stderr), daemon=True)
        reader.start()
        try:
            try:
                process.stdin.write(question)
                process.stdin.close()
            except OSError:
                pass
            for row in process.stdout:
                self.say(row.rstrip())
            process.wait()
            reader.join(2)
        finally:
            late.cancel()
            with self.lock:
                self.process = None
        if process.returncode and not self.cancelled:
            rows = [row.strip() for row in trouble if row.strip()]
            self.complain(f"{agent['title']} stopped: {rows[-1][:300] if rows else 'no reason given'}", RED)
        elif self.cancelled:
            self.note("Stopped.", DIM)
