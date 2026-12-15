#!/usr/bin/env python3
"""
Steve CLI - A simple tool to run jobs from jobs.yaml with proper environment setup.

Usage:
    steve jobs ls              List all available jobs
    steve jobs run <job-name>  Run a job with its environment variables
    steve setup all            Decrypt SOPS-encrypted .env files
"""

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Any, Optional

import click
from dotenv import load_dotenv, dotenv_values
import questionary
import yaml


class JobsConfig:
    def __init__(self, jobs_file: Optional[Path] = None):
        self.jobs_file = jobs_file or Path.cwd() / "jobs.yaml"
        self.jobs: List[Dict[str, Any]] = []
        self._load_jobs()

    def _load_jobs(self) -> None:
        try:
            if not self.jobs_file.exists():
                click.echo(f"❌ Error: jobs.yaml not found at {self.jobs_file}", err=True)
                click.echo("Make sure you're in a directory with a jobs.yaml file", err=True)
                sys.exit(1)

            with open(self.jobs_file, 'r') as f:
                data = yaml.safe_load(f)

            if not data or 'jobs' not in data:
                click.echo("❌ Error: Invalid jobs.yaml format. Expected 'jobs' key at root", err=True)
                sys.exit(1)

            self.jobs = data['jobs']

        except yaml.YAMLError as e:
            click.echo(f"❌ Error parsing jobs.yaml: {e}", err=True)
            sys.exit(1)
        except Exception as e:
            click.echo(f"❌ Error reading jobs.yaml: {e}", err=True)
            sys.exit(1)

    def get_job(self, job_name: str) -> Optional[Dict[str, Any]]:
        for job in self.jobs:
            if job.get('name') == job_name:
                return job
        return None

    def _job_depths(self) -> dict[str, int]:
        depths: dict[str, int] = {}
        for job in self.jobs:
            name = job.get("name", "")
            parents = job.get("dependsOn", [])
            depths[name] = max((depths.get(p, 0) for p in parents), default=-1) + 1
        return depths

    def list_jobs(self) -> List[questionary.Choice]:
        depths = self._job_depths()
        choices = []
        for job in self.jobs:
            name = job.get("name", "unnamed")
            depth = depths.get(name, 0)
            indent = "     " * depth
            prefix = "└─ " if depth > 0 else ""
            choices.append(questionary.Choice(title=f"{indent}{prefix}{name}", value=name))
        return choices


def run_job_command(job: Dict[str, Any]) -> int:
    command = job.get('command', [])
    if not command:
        click.echo(f"❌ Error: No command specified for job '{job.get('name')}'", err=True)
        return 1

    env = os.environ.copy()
    for env_filename in [".env", ".workspaces.env"]:
        env_path = Path.cwd() / env_filename
        if env_path.exists():
            env.update({k: v for k, v in dotenv_values(env_path).items() if v is not None})
    job_env = job.get('env', {})
    for key, value in job_env.items():
        env[key] = str(value)

    job_name = job.get('name', 'unnamed')
    click.echo(f"🚀 Running job: {click.style(job_name, fg='blue', bold=True)}")
    click.echo(f"📝 Command: {click.style(' '.join(command), fg='cyan')}")

    if job_env:
        click.echo("🌍 Environment variables:")
        for key, value in job_env.items():
            click.echo(f"   {click.style(key, fg='green')}={click.style(str(value), fg='yellow')}")

    click.echo()

    try:
        result = subprocess.run(command, env=env, cwd=Path.cwd())
        return result.returncode
    except FileNotFoundError:
        click.echo(f"❌ Error: Command not found: {command[0]}", err=True)
        return 127
    except Exception as e:
        click.echo(f"❌ Error running command: {e}", err=True)
        return 1


@click.group()
@click.option('--trace', is_flag=True, default=False, help='Print timing information for Trino queries.', envvar='STEVE_TRACE')
@click.pass_context
def main(ctx: click.Context, trace: bool):
    """Steve CLI - Run jobs and manage environment setup."""
    ctx.ensure_object(dict)
    ctx.obj['trace'] = trace
    if trace:
        os.environ['STEVE_TRINO_TRACE'] = '1'


@main.group(invoke_without_command=True)
@click.option('--jobs-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to jobs.yaml file (default: ./jobs.yaml)')
@click.pass_context
def jobs(ctx: click.Context, jobs_file: Optional[Path]):
    """Manage and run jobs from jobs.yaml."""
    if ctx.invoked_subcommand is not None:
        return
    config = JobsConfig(jobs_file)
    choices = config.list_jobs()
    if not choices:
        click.echo("❌ No jobs found in jobs.yaml")
        return
    choice = questionary.select(
        "Select a job to run:",
        choices=choices,
    ).ask()
    if choice is None:
        sys.exit(0)
    job = config.get_job(choice)
    sys.exit(run_job_command(job))


@jobs.command('ls')
@click.option('--jobs-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to jobs.yaml file (default: ./jobs.yaml)')
def jobs_list(jobs_file: Optional[Path]):
    """List all available jobs."""
    config = JobsConfig(jobs_file)

    if not config.jobs:
        click.echo("❌ No jobs found in jobs.yaml")
        return

    click.echo(f"📋 Available jobs in {click.style(str(config.jobs_file), fg='cyan')}:")
    click.echo()

    for job_data in config.jobs:
        name = job_data.get('name', 'unnamed')
        command = job_data.get('command', [])
        cron = job_data.get('cron')
        depends_on = job_data.get('dependsOn', [])
        env_vars = job_data.get('env', {})

        click.echo(f"  {click.style(name, fg='blue', bold=True)}")
        if command:
            click.echo(f"    Command: {click.style(' '.join(command), fg='cyan')}")
        if cron:
            click.echo(f"    Schedule: {click.style(cron, fg='yellow')}")
        if depends_on:
            click.echo(f"    Depends on: {click.style(', '.join(depends_on), fg='magenta')}")
        if env_vars:
            click.echo(f"    Environment: {click.style(f'{len(env_vars)} variables', fg='green')}")
            for key, value in env_vars.items():
                click.echo(f"      {key}={value}")
        click.echo()


def _follow_job_run(datameshx_url: str, token: str, job_run_id: str, workspace_id: str) -> None:
    """Subscribe to watchJobRun SSE and stream until DONE. Exits 1 on failure."""
    import urllib.request as _urlreq
    import urllib.parse as _urlparse
    import json as _json

    input_json = _json.dumps({'json': {'jobRunId': job_run_id, 'workspaceId': workspace_id}})
    params = _urlparse.urlencode({'input': input_json})
    url = f"{datameshx_url}/trpc/watchJobRun?{params}"
    req = _urlreq.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "text/event-stream"})

    _status_colors = {
        'JOB_QUEUED': 'yellow', 'JOB_STARTED': 'cyan',
        'JOB_SUCCESS': 'green', 'JOB_FAILED': 'red',
        'JOB_ALREADY_RUNNING': 'yellow', 'JOB_CIRCUIT_BREAKER_OPEN': 'red',
    }
    _status_labels = {
        'JOB_QUEUED': '⏳ queued', 'JOB_STARTED': '▶ started',
        'JOB_SUCCESS': '✓ success', 'JOB_FAILED': '✗ failed',
        'JOB_ALREADY_RUNNING': '⏭  already running', 'JOB_CIRCUIT_BREAKER_OPEN': '⛔ circuit breaker open',
    }

    try:
        with _urlreq.urlopen(req, timeout=600) as resp:
            for raw_line in resp:
                line = raw_line.decode('utf-8').rstrip('\r\n')
                if not line.startswith('data: '):
                    continue
                try:
                    payload = _json.loads(line[6:])
                    evt = payload.get('json', payload) if isinstance(payload, dict) else {}
                    if not isinstance(evt, dict):
                        continue
                    t = evt.get('type')
                    if t == 'LOG':
                        click.echo(evt.get('line', ''))
                    elif t == 'STATUS':
                        status = evt.get('status', '')
                        msg = evt.get('message', '')
                        label = _status_labels.get(status, status)
                        color = _status_colors.get(status, 'white')
                        click.secho(f"  [{label}]{' — ' + msg if msg else ''}", fg=color)
                    elif t == 'DONE':
                        if not evt.get('success'):
                            click.secho(f"✗ Job failed (exitCode={evt.get('exitCode', '?')})", fg='red', err=True)
                            raise SystemExit(1)
                        click.secho("✓ Job finished successfully.", fg='green')
                except Exception:
                    continue
    except SystemExit:
        raise
    except Exception as e:
        raise click.ClickException(f"Error following job run: {e}")


def _follow_job_chain(datameshx_url: str, token: str, workspace_id: str, root_job_name: str, root_job_run_id: str) -> None:
    """Subscribe to watchJobChain SSE and stream until all transitive jobs complete."""
    import urllib.request as _urlreq
    import urllib.parse as _urlparse
    import json as _json

    _status_colors = {
        'JOB_QUEUED': 'yellow', 'JOB_STARTED': 'cyan',
        'JOB_SUCCESS': 'green', 'JOB_FAILED': 'red',
        'JOB_ALREADY_RUNNING': 'yellow', 'JOB_CIRCUIT_BREAKER_OPEN': 'red',
    }
    _status_labels = {
        'JOB_QUEUED': '⏳ queued', 'JOB_STARTED': '▶ started',
        'JOB_SUCCESS': '✓ success', 'JOB_FAILED': '✗ failed',
        'JOB_ALREADY_RUNNING': '⏭  already running', 'JOB_CIRCUIT_BREAKER_OPEN': '⛔ circuit breaker open',
    }
    input_json = _json.dumps({'json': {
        'workspaceId': workspace_id,
        'rootJobName': root_job_name,
        'rootJobRunId': root_job_run_id,
    }})
    params = _urlparse.urlencode({'input': input_json})
    url = f"{datameshx_url}/trpc/watchJobChain?{params}"
    req = _urlreq.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "text/event-stream"})
    try:
        with _urlreq.urlopen(req, timeout=600) as resp:
            for raw_line in resp:
                line = raw_line.decode('utf-8').rstrip('\r\n')
                if not line.startswith('data: '):
                    continue
                try:
                    payload = _json.loads(line[6:])
                    evt = payload.get('json', payload) if isinstance(payload, dict) else {}
                    if not isinstance(evt, dict):
                        continue
                    t = evt.get('type')
                    if t == 'LOG':
                        click.echo(evt.get('line', ''))
                    elif t == 'STATUS':
                        status = evt.get('status', '')
                        msg = evt.get('message', '')
                        label = _status_labels.get(status, status)
                        color = _status_colors.get(status, 'white')
                        click.secho(f"  [{msg or root_job_name}] {label}", fg=color)
                    elif t == 'DONE':
                        if not evt.get('success'):
                            click.secho(f"✗ Job chain failed (exitCode={evt.get('exitCode', '?')})", fg='red', err=True)
                            raise SystemExit(1)
                        click.secho("✓ Job chain finished successfully.", fg='green')
                except Exception:
                    continue
    except SystemExit:
        raise
    except Exception as e:
        raise click.ClickException(f"Error following job chain: {e}")


@jobs.command('run')
@click.argument('job_name')
@click.option('--jobs-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to jobs.yaml file (default: ./jobs.yaml)')
@click.option('--remote', is_flag=True, help='Trigger the job via the platform API instead of running locally.')
@click.option('--workspace', 'workspace_name', default=None, help='Workspace name (required for --remote).')
@click.option('--stage', default=None, help='Stage to target (for --remote).')
@click.option('--follow', is_flag=True, help='Stream job logs and wait for completion (exit 1 on failure).')
@click.option('--transitive', is_flag=True, help='With --follow: also follow all transitively dependent jobs.')
def jobs_run(job_name: str, jobs_file: Optional[Path], remote: bool, workspace_name: str | None, stage, follow: bool, transitive: bool):
    """Run a job by name."""
    if remote:
        _, datameshx_url, token = _resolve_stage(stage)
        ws_id = _resolve_workspace_id(datameshx_url, token, workspace_name)
        result = _trpc_mutation(datameshx_url, token, 'triggerJob',
                                {'workspaceId': ws_id, 'jobName': job_name})
        raw = (result.get('result') or {}).get('data', {})
        data = raw.get('json', raw)  # unwrap superjson transformer
        run_id = data.get('jobRunId', '?')
        if data.get('skipped'):
            click.secho(f"⏭  Job '{job_name}' already running (jobRunId={run_id})", fg='yellow')
        else:
            click.secho(f"✓ Job '{job_name}' triggered (jobRunId={run_id})", fg='green')
        if follow and run_id != '?':
            if transitive:
                _follow_job_chain(datameshx_url, token, ws_id, job_name, run_id)
            else:
                _follow_job_run(datameshx_url, token, run_id, ws_id)
        return

    config = JobsConfig(jobs_file)
    job = config.get_job(job_name)
    if not job:
        available = config.list_jobs()
        click.echo(f"❌ Error: Job '{job_name}' not found", err=True)
        if available:
            click.echo(f"Available jobs: {', '.join(available)}", err=True)
        sys.exit(1)
    sys.exit(run_job_command(job))


APPS_DIR = Path.home() / ".steve" / "apps"
AUTH_PROXY_INTERNAL_URL = "http://auth-proxy-service"
APP_NAME_PREFIX = "term-"


class AppsConfig:
    def __init__(self, apps_file: Optional[Path] = None):
        self.apps_file = apps_file or Path.cwd() / "apps.yaml"
        self.apps: List[Dict[str, Any]] = []
        self._load_apps()

    def _load_apps(self) -> None:
        try:
            if not self.apps_file.exists():
                click.echo(f"❌ Error: apps.yaml not found at {self.apps_file}", err=True)
                click.echo("Make sure you're in a directory with an apps.yaml file", err=True)
                sys.exit(1)

            with open(self.apps_file, 'r') as f:
                data = yaml.safe_load(f)

            if not data or 'apps' not in data:
                click.echo("❌ Error: Invalid apps.yaml format. Expected 'apps' key at root", err=True)
                sys.exit(1)

            self.apps = data['apps']

        except yaml.YAMLError as e:
            click.echo(f"❌ Error parsing apps.yaml: {e}", err=True)
            sys.exit(1)
        except Exception as e:
            click.echo(f"❌ Error reading apps.yaml: {e}", err=True)
            sys.exit(1)

    def get_app(self, app_name: str) -> Optional[Dict[str, Any]]:
        for app in self.apps:
            if app.get('name') == app_name:
                return app
        return None

    def list_apps(self) -> List[str]:
        return [app.get('name', 'unnamed') for app in self.apps]


def _get_session_name() -> Optional[str]:
    return os.environ.get('SESSION_NAME') or socket.gethostname()


def _pid_file(app_name: str) -> Path:
    return APPS_DIR / f"{app_name}.pid"


def _url_file(app_name: str) -> Path:
    return APPS_DIR / f"{app_name}.url"


def _get_running_pid(app_name: str) -> Optional[int]:
    pf = _pid_file(app_name)
    if not pf.exists():
        return None
    try:
        pid = int(pf.read_text().strip())
        os.kill(pid, 0)
        return pid
    except (ValueError, OSError):
        pf.unlink(missing_ok=True)
        return None


def _register_app(session_name: str, app_name: str, port: int) -> Optional[Dict[str, Any]]:
    import urllib.request
    import json
    url = f"{AUTH_PROXY_INTERNAL_URL}/api/internal/register-app"
    payload = json.dumps({"sessionName": session_name, "appName": app_name, "port": port}).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read())
    except Exception as e:
        click.echo(f"⚠️  Failed to register app with auth-proxy: {e}", err=True)
        return None


def _deregister_app(session_name: str, app_name: str) -> None:
    import urllib.request
    import json
    url = f"{AUTH_PROXY_INTERNAL_URL}/api/internal/register-app"
    payload = json.dumps({"sessionName": session_name, "appName": app_name}).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="DELETE")
    try:
        urllib.request.urlopen(req, timeout=5)
    except Exception:
        pass


@main.group(invoke_without_command=True)
@click.option('--apps-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to apps.yaml file (default: ./apps.yaml)')
@click.pass_context
def apps(ctx: click.Context, apps_file: Optional[Path]):
    """Manage and run apps from apps.yaml inside the terminal."""
    if ctx.invoked_subcommand is not None:
        return
    config = AppsConfig(apps_file)
    app_names = config.list_apps()
    if not app_names:
        click.echo("❌ No apps found in apps.yaml")
        return
    choice = questionary.select(
        "Select an app to start:",
        choices=app_names,
    ).ask()
    if choice is None:
        sys.exit(0)
    app_def = config.get_app(choice)
    ctx.invoke(apps_start, app_name=choice, apps_file=apps_file)


@apps.command('status')
@click.argument('app_name', required=False, default=None)
@click.option('--apps-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to apps.yaml file (default: ./apps.yaml)')
def apps_status(app_name: Optional[str], apps_file: Optional[Path]):
    """Show status of one or all apps."""
    config = AppsConfig(apps_file)
    if not config.apps:
        click.echo("❌ No apps found in apps.yaml")
        return
    apps_to_show = [a for a in config.apps if a.get('name') == app_name] if app_name else config.apps
    if not apps_to_show:
        click.echo(f"❌ App '{app_name}' not found", err=True)
        sys.exit(1)
    for app_data in apps_to_show:
        name = app_data.get('name', 'unnamed')
        port = app_data.get('port', '?')
        pid = _get_running_pid(name)
        if pid:
            uf = _url_file(name)
            url = uf.read_text().strip() if uf.exists() else f'http://localhost:{port}'
            status = click.style('● running', fg='green')
            click.echo(f"  {click.style(name, fg='blue', bold=True)}  {status}  {click.style(url, fg='cyan')}  (PID {pid})")
        else:
            status = click.style('○ stopped', fg='yellow')
            click.echo(f"  {click.style(name, fg='blue', bold=True)}  {status}")


@apps.command('ls')
@click.option('--apps-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to apps.yaml file (default: ./apps.yaml)')
def apps_list(apps_file: Optional[Path]):
    """List all available apps."""
    config = AppsConfig(apps_file)
    if not config.apps:
        click.echo("❌ No apps found in apps.yaml")
        return

    click.echo(f"📋 Available apps in {click.style(str(config.apps_file), fg='cyan')}:")
    click.echo()

    for app_data in config.apps:
        name = app_data.get('name', 'unnamed')
        command = app_data.get('command', [])
        port = app_data.get('port', '?')
        env_vars = app_data.get('env', {})
        pid = _get_running_pid(name)
        status = click.style('● running', fg='green') if pid else click.style('○ stopped', fg='yellow')

        click.echo(f"  {click.style(name, fg='blue', bold=True)}  {status}")
        if command:
            click.echo(f"    Command: {click.style(' '.join(command), fg='cyan')}")
        click.echo(f"    Port: {click.style(str(port), fg='magenta')}")
        if pid:
            uf = _url_file(name)
            url = uf.read_text().strip() if uf.exists() else f'http://localhost:{port}'
            click.echo(f"    URL: {click.style(url, fg='cyan')}")
        if env_vars:
            click.echo(f"    Environment: {click.style(f'{len(env_vars)} variables', fg='green')}")
        click.echo()


@apps.command('start')
@click.argument('app_name', required=False, default=None)
@click.option('--apps-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to apps.yaml file (default: ./apps.yaml)')
def apps_start(app_name: Optional[str], apps_file: Optional[Path]):
    """Start an app by name and register it with the auth-proxy."""
    config = AppsConfig(apps_file)
    if app_name is None:
        all_names = config.list_apps()
        if not all_names:
            click.echo("❌ No apps found in apps.yaml")
            sys.exit(1)
        choices = [
            questionary.Choice(title=n, value=n, disabled="running")
            if _get_running_pid(n) else questionary.Choice(title=n, value=n)
            for n in all_names
        ]
        if all(c.disabled for c in choices):
            click.echo("⚠️  All apps are already running")
            return
        app_name = questionary.select(
            "Select an app to start:",
            choices=choices,
        ).ask()
        if app_name is None:
            sys.exit(0)
    app_def = config.get_app(app_name)
    if not app_def:
        available = config.list_apps()
        click.echo(f"❌ Error: App '{app_name}' not found", err=True)
        if available:
            click.echo(f"Available apps: {', '.join(available)}", err=True)
        sys.exit(1)

    session_name = _get_session_name()
    if not session_name:
        click.echo("❌ Error: SESSION_NAME environment variable not set. Are you running inside the terminal?", err=True)
        sys.exit(1)

    existing_pid = _get_running_pid(app_name)
    if existing_pid:
        click.echo(f"⚠️  App '{app_name}' is already running (PID {existing_pid})")
        uf = _url_file(app_name)
        if uf.exists():
            click.echo(f"🌐 Access at: {click.style(uf.read_text().strip(), fg='cyan')}")
        return

    command = app_def.get('command', [])
    port = app_def.get('port')
    env_vars = app_def.get('env', {})

    if not command:
        click.echo(f"❌ Error: No command specified for app '{app_name}'", err=True)
        sys.exit(1)
    if not port:
        click.echo(f"❌ Error: No port specified for app '{app_name}'", err=True)
        sys.exit(1)

    env = os.environ.copy()
    for env_filename in [".env", ".workspaces.env"]:
        env_path = config.apps_file.parent / env_filename
        if env_path.exists():
            env.update({k: v for k, v in dotenv_values(env_path).items() if v is not None})
    for key, value in env_vars.items():
        env[key] = str(value)

    APPS_DIR.mkdir(parents=True, exist_ok=True)
    log_file = APPS_DIR / f"{app_name}.log"

    click.echo(f"🚀 Starting app: {click.style(app_name, fg='blue', bold=True)}")
    click.echo(f"📝 Command: {click.style(' '.join(command), fg='cyan')}")
    click.echo(f"🔌 Port: {click.style(str(port), fg='magenta')}")

    app_cwd = config.apps_file.parent
    with open(log_file, 'a') as lf:
        proc = subprocess.Popen(command, env=env, cwd=app_cwd, stdout=lf, stderr=lf)

    time.sleep(1)
    if proc.poll() is not None:
        click.echo(f"❌ App '{app_name}' exited immediately (code {proc.returncode})", err=True)
        click.echo(f"📄 Last log output:", err=True)
        try:
            with open(log_file) as lf:
                click.echo(lf.read(), err=True)
        except Exception:
            pass
        sys.exit(1)

    _pid_file(app_name).write_text(str(proc.pid))

    result = _register_app(session_name, f"{APP_NAME_PREFIX}{app_name}", port)

    if result:
        click.echo(f"✅ App started (PID {proc.pid}) and registered with auth-proxy")
        public_url = result.get('url')
    else:
        click.echo(f"✅ App started (PID {proc.pid}), but registration with auth-proxy failed")
        public_url = None

    if public_url:
        click.echo(f"🌐 Access at: {click.style(public_url, fg='cyan')}")
    else:
        public_url = f'http://localhost:{port}'
        click.echo(f"🌐 Access at (local): {click.style(public_url, fg='yellow')}")

    _url_file(app_name).write_text(public_url)

    click.echo(f"📄 Logs: {click.style(str(log_file), fg='yellow')}")


@apps.command('stop')
@click.argument('app_name', required=False, default=None)
@click.option('--apps-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to apps.yaml file (default: ./apps.yaml)')
def apps_stop(app_name: Optional[str], apps_file: Optional[Path]):
    """Stop a running app and deregister it from the auth-proxy."""
    session_name = _get_session_name()

    if app_name is None:
        config = AppsConfig(apps_file)
        all_names = config.list_apps()
        if not all_names:
            click.echo("❌ No apps found in apps.yaml")
            sys.exit(1)
        choices = [
            questionary.Choice(title=n, value=n)
            if _get_running_pid(n) else questionary.Choice(title=n, value=n, disabled="stopped")
            for n in all_names
        ]
        if all(c.disabled for c in choices):
            click.echo("⚠️  No apps are running")
            return
        app_name = questionary.select(
            "Select an app to stop:",
            choices=choices,
        ).ask()
        if app_name is None:
            sys.exit(0)

    pid = _get_running_pid(app_name)
    if not pid:
        click.echo(f"⚠️  App '{app_name}' is not running")
        return

    try:
        os.kill(pid, signal.SIGTERM)
        click.echo(f"🛑 Stopped app '{app_name}' (PID {pid})")
    except OSError as e:
        click.echo(f"❌ Failed to stop process: {e}", err=True)

    _pid_file(app_name).unlink(missing_ok=True)
    _url_file(app_name).unlink(missing_ok=True)

    if session_name:
        _deregister_app(session_name, f"{APP_NAME_PREFIX}{app_name}")
        click.echo(f"🔌 Deregistered from auth-proxy")


@apps.command('restart')
@click.argument('app_name', required=False, default=None)
@click.option('--apps-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to apps.yaml file (default: ./apps.yaml)')
@click.pass_context
def apps_restart(ctx: click.Context, app_name: Optional[str], apps_file: Optional[Path]):
    """Restart a running app."""
    if app_name is None:
        config = AppsConfig(apps_file)
        all_names = config.list_apps()
        if not all_names:
            click.echo("❌ No apps found in apps.yaml")
            sys.exit(1)
        choices = [
            questionary.Choice(title=n, value=n)
            if _get_running_pid(n) else questionary.Choice(title=n, value=n, disabled="stopped")
            for n in all_names
        ]
        if all(c.disabled for c in choices):
            click.echo("⚠️  No apps are running")
            return
        app_name = questionary.select(
            "Select an app to restart:",
            choices=choices,
        ).ask()
        if app_name is None:
            sys.exit(0)
    ctx.invoke(apps_stop, app_name=app_name, apps_file=apps_file)
    ctx.invoke(apps_start, app_name=app_name, apps_file=apps_file)


@apps.command('logs')
@click.argument('app_name', required=False, default=None)
@click.option('--apps-file', '-f', type=click.Path(exists=True, path_type=Path),
              help='Path to apps.yaml file (default: ./apps.yaml)')
@click.option('--lines', '-n', default=50, show_default=True, help='Number of lines to show initially')
def apps_logs(app_name: Optional[str], apps_file: Optional[Path], lines: int):
    """Tail the log file for an app."""
    if app_name is None:
        config = AppsConfig(apps_file)
        all_names = config.list_apps()
        if not all_names:
            click.echo("❌ No apps found in apps.yaml")
            sys.exit(1)
        choices = [
            questionary.Choice(title=n, value=n)
            if (APPS_DIR / f"{n}.log").exists() else questionary.Choice(title=n, value=n, disabled="no logs")
            for n in all_names
        ]
        if all(c.disabled for c in choices):
            click.echo("⚠️  No log files found")
            return
        app_name = questionary.select(
            "Select an app to view logs:",
            choices=choices,
        ).ask()
        if app_name is None:
            sys.exit(0)

    log_file = APPS_DIR / f"{app_name}.log"
    if not log_file.exists():
        click.echo(f"❌ No log file found for '{app_name}' at {log_file}", err=True)
        sys.exit(1)

    click.echo(f"📄 Logs for {click.style(app_name, fg='blue', bold=True)} ({log_file}):\n")
    try:
        subprocess.call(["tail", f"-n{lines}", "-f", str(log_file)])
    except KeyboardInterrupt:
        pass


SETUP_IGNORE = [".env.example", ".env.template"]


@main.group()
def setup():
    """Setup commands for environment configuration."""
    pass


@setup.command("env")
@click.option("--workspace", "workspace_name_or_id", default=None, metavar="NAME_OR_ID",
              help="Fetch env vars from the platform API (no sops/age needed). Pass workspace name or ID.")
@click.option("--stage", default=None, help="Stage to target (e.g. dev, prod). Used with --workspace.")
@click.option("--out", "out_file", default=".env", show_default=True,
              help="Output .env file path when using --workspace.")
def setup_env(workspace_name_or_id: str | None, stage: str | None, out_file: str):
    """Decrypt SOPS-encrypted .env files, or fetch env vars from the platform API.

    Without --workspace: decrypts *.enc.env files in the current directory using sops.

    With --workspace NAME_OR_ID: calls the platform API and writes env vars to .env
    without needing sops or age installed.
    """
    if workspace_name_or_id:
        _setup_env_via_api(workspace_name_or_id, stage, out_file)
        return

    # --- SOPS path (original behaviour) ---
    cwd = Path.cwd()
    found: List[Path] = []
    for pattern in ["*.enc.env", "*.encrypted.env"]:
        found.extend(sorted(cwd.glob(pattern)))

    found = [f for f in found if f.name not in SETUP_IGNORE]

    if not found:
        click.echo("No *.enc.env or *.encrypted.env files found.")
        click.echo("Tip: use --workspace NAME to fetch env vars from the platform API without sops.")
        return

    for enc_file in found:
        click.echo(f"\n📄 Found: {click.style(enc_file.name, fg='blue', bold=True)}")

        content = enc_file.read_text()
        if "ENC[" not in content and "sops:" not in content:
            # Post-vault-migration: .enc.env is a plain identity file (WORKSPACE_NAME/WORKSPACE_ID only).
            # Auto-fall back to the platform API to fetch the full set of workspace secrets.
            plain_vars = {
                k: v
                for raw in content.splitlines()
                if "=" in (ln := raw.strip()) and not ln.startswith("#")
                for k, v in [ln.split("=", 1)]
            }
            ws_id = plain_vars.get("WORKSPACE_ID")
            if ws_id:
                click.echo(f"   ℹ️  Plain .enc.env — fetching secrets from platform API (workspace: {ws_id})…")
                _setup_env_via_api(ws_id, stage, out_file)
                return
            click.echo("   ⚠️  Not SOPS encrypted, skipping.")
            continue

        result = subprocess.run(
            ["sops", "-d", str(enc_file)],
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            click.echo(f"   ❌ Decryption failed: {result.stderr.strip()}", err=True)
            continue

        keys = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                keys.append(line.split("=", 1)[0])

        if keys:
            click.echo(f"   🔑 Keys: {click.style(', '.join(keys), fg='green')}")

        stem = enc_file.name.replace(".encrypted.env", "").replace(".enc.env", "")
        out = cwd / f"{stem}.env"
        out.write_text(result.stdout)

        click.echo(f"   ✅ Decrypted -> {click.style(out.name, fg='cyan')}")
        cmd = f"""set -a
        source {out.name}
        set +a"""

        click.echo(f"   💡 Run:\n{click.style(cmd, fg='yellow')}")


def _setup_env_via_api(workspace_name_or_id: str, stage: str | None, out_file: str) -> None:
    """Fetch workspace env vars from the platform API and write to a .env file."""
    import json as _json
    import urllib.parse as _urlparse
    import urllib.request as _urlreq

    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}] Fetching env vars for workspace '{workspace_name_or_id}'...", fg="cyan")

    # Resolve name → ID if needed
    ws_id = _resolve_workspace_id(datameshx_url, token, workspace_name_or_id)

    params = _urlparse.urlencode({"input": _json.dumps({"json": {"id": ws_id}})})
    req = _urlreq.Request(
        f"{datameshx_url}/trpc/getWorkspaceSecrets?{params}",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with _urlreq.urlopen(req, timeout=15) as resp:
            data = _json.loads(resp.read().decode())
    except Exception as e:
        raise click.ClickException(f"Failed to fetch secrets: {e}")

    result = data.get("result", {}).get("data", {}).get("json", {})
    env_vars: dict = result.get("envVars", {})

    if not env_vars:
        raise click.ClickException("No envVars returned from the platform API. Is the workspace provisioned?")

    out_path = Path(out_file)
    lines = [f"{k}={v}" for k, v in sorted(env_vars.items())]
    out_path.write_text("\n".join(lines) + "\n")

    keys = list(env_vars.keys())
    click.secho(f"🔑 Keys: {', '.join(keys)}", fg="green")
    click.secho(f"✅ Written -> {click.style(str(out_path), fg='cyan')}")
    click.secho(f"💡 Run:\n{click.style(f'set -a && source {out_file} && set +a', fg='yellow')}")

def _detect_workspaces() -> List[str]:
    tiers = {"BRONZE", "SILVER", "GOLD"}
    workspaces = set()
    for key in os.environ:
        if key.endswith("_ACCESS_KEY"):
            prefix = key[: -len("_ACCESS_KEY")]
            if prefix not in tiers:
                workspaces.add(prefix)
    return sorted(workspaces)


def _build_tree(keys: List[str]) -> Dict[str, Any]:
    tree: Dict[str, Any] = {}
    for key in keys:
        parts = key.split("/")
        node = tree
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = None
    return tree


def _print_tree(node: Dict[str, Any], prefix: str = "", is_last: bool = True) -> None:
    items = sorted(node.items())
    for i, (name, child) in enumerate(items):
        last = i == len(items) - 1
        connector = "└── " if last else "├── "
        click.echo(f"{prefix}{connector}{name}")
        if child is not None:
            extension = "    " if last else "│   "
            _print_tree(child, prefix + extension, last)


def _list_bucket(storage_kwargs: dict, label: str, bucket_name: str) -> tuple:
    click.echo(f"  {click.style(label, fg='cyan')} ({bucket_name})")
    try:
        from steve_cli.storage import S3Storage
        storage = S3Storage(**storage_kwargs)
        keys = storage.list_all()
        if not keys:
            click.echo("    (empty)")
        else:
            tree = _build_tree(keys)
            _print_tree(tree, prefix="    ")
        return storage, keys
    except EnvironmentError as e:
        click.echo(f"    ⚠️  {e}", err=True)
    except Exception as e:
        click.echo(f"    ❌ {e}", err=True)
    return None, []


@main.command("buckets")
@click.option('--env-file', '-e', type=click.Path(path_type=Path), multiple=True,
              help='Path to .env file(s). Can be specified multiple times. Defaults to .env and .workspaces.env')
def buckets(env_file: tuple):
    """List all S3 buckets detected from env variables and show their files as a tree."""
    cwd = Path.cwd()
    env_files = [Path(f) for f in env_file] if env_file else [cwd / ".env", cwd / ".workspaces.env"]
    for ef in env_files:
        load_dotenv(ef)
    tiers = ["bronze", "silver", "gold"]

    options: List[Dict[str, Any]] = []

    bare_tiers = [t for t in tiers if os.getenv(f"{t.upper()}_ACCESS_KEY")]
    for tier in bare_tiers:
        bucket_name = os.getenv(f"{tier.upper()}_BUCKET", "")
        options.append({
            "label": f"default / {tier} ({bucket_name})",
            "kwargs": {"tier": tier},
            "bucket_name": bucket_name,
            "tier": tier,
        })

    for ws in _detect_workspaces():
        for tier in tiers:
            bucket_name = os.getenv(f"{ws}_BUCKET_{tier.upper()}")
            if not bucket_name:
                continue
            options.append({
                "label": f"{ws} / {tier} ({bucket_name})",
                "kwargs": {"tier": tier, "workspace": ws.lower().replace("_", "-")},
                "bucket_name": bucket_name,
                "tier": tier,
            })

    if not options:
        click.echo("No bucket env variables found (expected: BRONZE_ACCESS_KEY or {WORKSPACE}_ACCESS_KEY).")
        return

    choice = questionary.select(
        "Select a bucket to list:",
        choices=[o["label"] for o in options],
    ).ask()

    if choice is None:
        sys.exit(0)

    selected = next(o for o in options if o["label"] == choice)
    storage, keys = _list_bucket(selected["kwargs"], selected["tier"], selected["bucket_name"])

    if not storage or not keys:
        return

    file_choice = questionary.select(
        "View a file (or press Esc to exit):",
        choices=["(done)"] + keys,
    ).ask()

    if not file_choice or file_choice == "(done)":
        return

    click.echo(f"\n📄 {click.style(file_choice, fg='cyan')}\n")
    try:
        import tempfile
        data = storage.get_bytes(file_choice)
        suffix = Path(file_choice).suffix
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        if not shutil.which("vd"):
            click.secho("visidata not found. Install it with: uv pip install 'steve-cli[visidata]'", fg="yellow")
            return
        subprocess.call(["vd", tmp_path])
    except Exception as e:
        click.secho(f"❌ Could not open file: {e}", fg="red", err=True)


def _list_trino_tables(storage_kwargs: dict, label: str) -> tuple:
    click.echo(f"  {click.style(label, fg='cyan')}")
    try:
        from steve_cli.storage.trino import TrinoStorage
        storage = TrinoStorage(**storage_kwargs)
        tables = storage.list()
        if not tables:
            click.echo("    (no tables)")
        else:
            for t in tables:
                click.echo(f"    ├── {t}")
        return storage, tables
    except EnvironmentError as e:
        click.echo(f"    ⚠️  {e}", err=True)
    except Exception as e:
        click.echo(f"    ❌ {e}", err=True)
    return None, []


@main.group("tables", invoke_without_command=True)
@click.option('--env-file', '-e', type=click.Path(path_type=Path), multiple=True,
              help='Path to .env file(s). Can be specified multiple times. Defaults to .env and .workspaces.env')
@click.option('--schema', '-s', default=None,
              help='Schema to use, e.g. "default/bronze" or "myworkspace/silver". Skips interactive prompt.')
@click.option('--table', '-t', default=None,
              help='Table name to open directly. Skips interactive prompt.')
@click.option('--output', '-o', default='visidata',
              type=click.Choice(['visidata', 'table', 'csv', 'json']),
              help='Output format: visidata (interactive), table, csv, or json.')
@click.pass_context
def tables(ctx: click.Context, env_file: tuple, schema: str | None, table: str | None, output: str):
    """List Iceberg tables via Trino and view their contents."""
    if ctx.invoked_subcommand is not None:
        return
    cwd = Path.cwd()
    env_files = [Path(f) for f in env_file] if env_file else [cwd / ".env", cwd / ".workspaces.env"]
    for ef in env_files:
        load_dotenv(ef)

    from steve_cli.auth import get_service_url
    if not get_service_url("trino", os.getenv("WORKSPACE_ID")):
        click.secho("Not logged in — run `steve login` to configure credentials.", fg="yellow")
        return

    tiers = ["bronze", "silver", "gold"]
    options: List[Dict[str, Any]] = []

    bare_tiers = [t for t in tiers if os.getenv(f"{t.upper()}_ACCESS_KEY")]
    for tier in bare_tiers:
        options.append({
            "label": f"default / {tier}",
            "kwargs": {"tier": tier},
        })

    for ws in _detect_workspaces():
        for tier in tiers:
            if not os.getenv(f"{ws}_ACCESS_KEY_{tier.upper()}") and not os.getenv(f"{ws}_ACCESS_KEY"):
                continue
            options.append({
                "label": f"{ws} / {tier}",
                "kwargs": {"tier": tier, "workspace": ws.lower().replace("_", "-")},
            })

    if not options:
        click.echo("No Trino storage variables found (expected: BRONZE_ACCESS_KEY or {WORKSPACE}_ACCESS_KEY).")
        return

    if schema:
        parts = [p.strip() for p in schema.split("/")]
        if len(parts) == 2:
            ws_part, tier_part = parts
            normalized = f"{ws_part} / {tier_part}"
            selected = next((o for o in options if o["label"].lower() == normalized.lower()), None)
            if not selected:
                click.secho(f"Schema '{schema}' not found. Available: {', '.join(o['label'] for o in options)}", fg="red")
                return
        else:
            click.secho("--schema must be in format 'workspace/tier' or 'default/tier'", fg="red")
            return
    else:
        choice = questionary.select(
            "Select a schema to list:",
            choices=[o["label"] for o in options],
        ).ask()
        if choice is None:
            sys.exit(0)
        selected = next(o for o in options if o["label"] == choice)

    storage, table_names = _list_trino_tables(selected["kwargs"], selected["label"])

    if not storage or not table_names:
        return

    if table:
        if table not in table_names:
            click.secho(f"Table '{table}' not found. Available: {', '.join(table_names)}", fg="red")
            return
        table_choice = table
    else:
        table_choice = questionary.select(
            "View a table (or press Esc to exit):",
            choices=["(done)"] + table_names,
        ).ask()
        if not table_choice or table_choice == "(done)":
            return

    click.echo(f"\n📊 {click.style(table_choice, fg='cyan')}\n")
    try:
        if output == 'visidata':
            import tempfile
            data = storage.get_bytes(table_choice)
            with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as tmp:
                tmp.write(data)
                tmp_path = tmp.name
            if not shutil.which("vd"):
                click.secho("visidata not found. Install it with: uv pip install 'steve-cli[visidata]'", fg="yellow")
                return
            subprocess.call(["vd", tmp_path])
        else:
            rows = storage._execute(f"SELECT * FROM {storage.catalog}.{storage.schema}.{storage._table_name(table_choice)}")
            if not rows:
                click.echo("(no rows)")
                return
            if output == 'json':
                import json
                click.echo(json.dumps(rows, indent=2, default=str))
            elif output == 'csv':
                import csv
                import io as _io
                buf = _io.StringIO()
                writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
                click.echo(buf.getvalue(), nl=False)
            elif output == 'table':
                cols = list(rows[0].keys())
                widths = [max(len(c), max(len(str(r.get(c, ''))) for r in rows)) for c in cols]
                header = '  '.join(c.ljust(w) for c, w in zip(cols, widths))
                sep = '  '.join('-' * w for w in widths)
                click.echo(header)
                click.echo(sep)
                for row in rows:
                    click.echo('  '.join(str(row.get(c, '')).ljust(w) for c, w in zip(cols, widths)))
    except Exception as e:
        click.secho(f"❌ Could not open table: {e}", fg="red", err=True)


@tables.command("ls")
@click.option("--tier", default="bronze", type=click.Choice(["bronze", "silver", "gold"]), show_default=True)
@click.option("--schema", "schema_override", default=None, help="Trino schema (default: current git branch)")
def tables_ls(tier: str, schema_override: str | None):
    """List table names in a tier, one per line."""
    _cwd = Path.cwd()
    for _ef in [".env", ".workspaces.env"]:
        load_dotenv(_cwd / _ef)
    from steve_cli.storage.branch import get_branch_prefix
    from steve_cli.storage.trino import TrinoStorage

    storage = TrinoStorage(tier=tier)
    table_names = storage.list()
    if not table_names:
        schema = schema_override or get_branch_prefix()
        click.echo(f"No tables found in {storage.catalog}.{schema}.")
        return
    for t in sorted(table_names):
        click.echo(t)


@main.group()
def policies():
    """Manage and apply access policies via the Policy Control Plane."""
    pass


@policies.command("apply")
@click.option('--file', '-f', type=click.Path(path_type=Path),
              help='Path to policies YAML file (default: ./policies/access.yaml)')
@click.option('--validate', type=click.Choice(["warn", "error"]), default=None,
              help='Validate schema/table references against Trino after applying (warn: print issues, error: fail if any found)')
def policies_apply(file: Path | None, validate: str | None):
    """Apply access policies from a YAML file to the Policy Control Plane."""
    from dotenv import load_dotenv
    load_dotenv(".env", override=False)

    from steve_cli.policies import PolicyClient
    policies_file = Path(file) if file else None
    try:
        branch, sanitized = PolicyClient().apply_from_file(policies_file, validate=validate)
        click.secho(f"Branch: {branch} → schema: {sanitized}", fg="cyan")
        click.secho("Policies applied successfully.", fg="green")
    except FileNotFoundError as e:
        click.secho(str(e), fg="red", err=True)
        sys.exit(1)
    except Exception as e:
        click.secho(f"ERROR: {e}", fg="red", bold=True, err=True)
        sys.exit(1)


@policies.command("ls")
def policies_ls():
    """List all registered PDPs and their attached workspaces."""
    from dotenv import load_dotenv
    load_dotenv(".env", override=False)
    from steve_cli.policies import PolicyClient
    try:
        pdps = PolicyClient().list_pdps()
    except Exception as e:
        click.secho(f"ERROR: {e}", fg="red", bold=True, err=True)
        sys.exit(1)
    if not pdps:
        click.echo("No PDPs registered.")
        return
    for pdp in pdps:
        workspaces = [w.get("workspace", "") for w in pdp.get("workspaces", [])]
        policies_count = len(pdp.get("policies", []))
        click.echo(
            f"  {click.style(pdp['name'], fg='blue', bold=True)}"
            f"  {click.style(pdp['type'], fg='cyan')}"
            f"  {click.style(pdp['endpoint'], fg='bright_black')}"
        )
        if workspaces:
            click.echo(f"    workspaces: {', '.join(workspaces)}")
        if pdp.get("policies"):
            names = [p.get("name", p.get("id", "?")) for p in pdp["policies"]]
            click.echo(f"    policies:   {', '.join(names)}")
        else:
            click.echo(f"    policies:   (none)")


@policies.command("show")
@click.argument("pdp_name", required=False, default=None)
def policies_show(pdp_name: str | None):
    """Show full policy content for a PDP (interactive if name omitted)."""
    from dotenv import load_dotenv
    load_dotenv(".env", override=False)
    from steve_cli.policies import PolicyClient
    try:
        pdps = PolicyClient().list_pdps()
    except Exception as e:
        click.secho(f"ERROR: {e}", fg="red", bold=True, err=True)
        sys.exit(1)
    if not pdps:
        click.echo("No PDPs registered.")
        return
    if pdp_name is None:
        pdp_name = questionary.select(
            "Select a PDP:",
            choices=[p["name"] for p in pdps],
        ).ask()
        if pdp_name is None:
            sys.exit(0)
    pdp = next((p for p in pdps if p["name"] == pdp_name), None)
    if not pdp:
        click.secho(f"PDP '{pdp_name}' not found.", fg="red", err=True)
        sys.exit(1)
    click.echo(f"\n{click.style(pdp['name'], fg='blue', bold=True)}  {pdp['type']}  {pdp['endpoint']}")
    import json as _json
    policies_list = pdp.get("policies", [])
    fragments_list = pdp.get("fragments", [])
    if not policies_list and not fragments_list:
        click.echo("  (no policies)")
        return
    for pol in policies_list:
        click.echo(f"\n  {click.style(pol.get('name', pol.get('id', '?')), fg='cyan')}  {click.style('rego', fg='bright_black')}")
        content = pol.get("content", pol.get("rawContent", ""))
        if isinstance(content, dict):
            content = _json.dumps(content, indent=2)
        for line in str(content).splitlines():
            click.echo(f"    {line}")
    for frag in fragments_list:
        updated = frag.get("updatedAt", frag.get("createdAt", ""))
        click.echo(f"\n  {click.style(frag.get('workspace', '?'), fg='cyan')}  {click.style(frag.get('syntax', '?'), fg='magenta')}  {click.style(updated, fg='bright_black')}")
        content = frag.get("content", {})
        for line in _json.dumps(content, indent=2).splitlines():
            click.echo(f"    {line}")


@policies.command("diff")
@click.option('--file', '-f', type=click.Path(path_type=Path),
              help='Path to policies YAML file (default: ./policies/access.yaml)')
@click.argument("pdp_name", required=False, default=None)
def policies_diff(file: Path | None, pdp_name: str | None):
    """Diff local access.yaml (expanded) against what is applied on a PDP."""
    from dotenv import load_dotenv
    load_dotenv(".env", override=False)
    import json as _json
    import difflib
    import yaml
    from steve_cli.policies import PolicyClient
    from steve_cli.storage.branch import get_branch_prefix

    path = Path(file) if file else Path.cwd() / "policies" / "access.yaml"
    if not path.exists():
        click.secho(f"Policies file not found: {path}", fg="red", err=True)
        sys.exit(1)

    config = yaml.safe_load(path.read_text())
    local_rules = config.get("rules", [])
    sanitized = get_branch_prefix()
    from steve_cli.policies.client import _expand_rules
    expanded = _expand_rules(local_rules, sanitized)
    local_text = _json.dumps({"rules": expanded}, indent=2)

    try:
        client = PolicyClient()
        pdps = client.list_pdps()
    except Exception as e:
        click.secho(f"ERROR: {e}", fg="red", bold=True, err=True)
        sys.exit(1)

    if not pdps:
        click.echo("No PDPs registered.")
        return

    if pdp_name is None:
        pdp_cfg = config.get("pdp", {})
        pdp_name = pdp_cfg.get("name")
        if pdp_name not in [p["name"] for p in pdps]:
            pdp_name = questionary.select(
                "Select a PDP to diff against:",
                choices=[p["name"] for p in pdps],
            ).ask()
            if pdp_name is None:
                sys.exit(0)

    pdp = next((p for p in pdps if p["name"] == pdp_name), None)
    if not pdp:
        click.secho(f"PDP '{pdp_name}' not found.", fg="red", err=True)
        sys.exit(1)

    remote_rules = []
    for frag in pdp.get("fragments", []):
        content = frag.get("content", {})
        if isinstance(content, dict) and "rules" in content:
            remote_rules.extend(content["rules"])
    for pol in pdp.get("policies", []):
        content = pol.get("content", {})
        if isinstance(content, dict) and "rules" in content:
            remote_rules.extend(content["rules"])
    remote_text = _json.dumps({"rules": remote_rules}, indent=2)

    diff = list(difflib.unified_diff(
        remote_text.splitlines(),
        local_text.splitlines(),
        fromfile=f"remote/{pdp_name}",
        tofile=f"local/{path.name} (branch: {sanitized})",
        lineterm="",
    ))

    if not diff:
        click.secho("No differences.", fg="green")
        return

    for line in diff:
        if line.startswith("+"):
            click.secho(line, fg="green")
        elif line.startswith("-"):
            click.secho(line, fg="red")
        else:
            click.echo(line)


@policies.command("rm")
@click.argument("pdp_name", required=False, default=None)
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip confirmation prompt.")
def policies_rm(pdp_name: str | None, yes: bool):
    """Delete a registered PDP (interactive if name omitted)."""
    from dotenv import load_dotenv
    load_dotenv(".env", override=False)
    from steve_cli.policies import PolicyClient
    try:
        client = PolicyClient()
        pdps = client.list_pdps()
    except Exception as e:
        click.secho(f"ERROR: {e}", fg="red", bold=True, err=True)
        sys.exit(1)
    if not pdps:
        click.echo("No PDPs registered.")
        return
    if pdp_name is None:
        pdp_name = questionary.select(
            "Select a PDP to delete:",
            choices=[p["name"] for p in pdps],
        ).ask()
        if pdp_name is None:
            sys.exit(0)
    pdp = next((p for p in pdps if p["name"] == pdp_name), None)
    if not pdp:
        click.secho(f"PDP '{pdp_name}' not found.", fg="red", err=True)
        sys.exit(1)
    if not yes:
        if not questionary.confirm(f"Delete PDP '{pdp_name}'?", default=False).ask():
            click.echo("Aborted.")
            return
    try:
        client.delete_pdp(pdp["id"])
        click.secho(f"Deleted PDP '{pdp_name}'.", fg="green")
    except Exception as e:
        click.secho(f"ERROR: {e}", fg="red", bold=True, err=True)
        sys.exit(1)


@policies.command("policy-rm")
@click.argument("pdp_name", required=False, default=None)
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip confirmation prompt.")
def policies_policy_rm(pdp_name: str | None, yes: bool):
    """Delete a raw rego policy from a PDP (interactive if name omitted)."""
    from dotenv import load_dotenv
    load_dotenv(".env", override=False)
    from steve_cli.policies import PolicyClient
    try:
        client = PolicyClient()
        pdps = client.list_pdps()
    except Exception as e:
        click.secho(f"ERROR: {e}", fg="red", bold=True, err=True)
        sys.exit(1)
    if not pdps:
        click.echo("No PDPs registered.")
        return
    if pdp_name is None:
        pdp_name = questionary.select(
            "Select a PDP:",
            choices=[p["name"] for p in pdps],
        ).ask()
        if pdp_name is None:
            sys.exit(0)
    pdp = next((p for p in pdps if p["name"] == pdp_name), None)
    if not pdp:
        click.secho(f"PDP '{pdp_name}' not found.", fg="red", err=True)
        sys.exit(1)
    policies_list = pdp.get("policies", [])
    if not policies_list:
        click.echo(f"No policies on PDP '{pdp_name}'.")
        return
    choices = [p.get("name", p.get("id", "?")) for p in policies_list]
    policy_name = questionary.select(
        "Select a policy to delete:",
        choices=choices,
    ).ask()
    if policy_name is None:
        sys.exit(0)
    policy = next((p for p in policies_list if p.get("name", p.get("id")) == policy_name), None)
    if not yes:
        if not questionary.confirm(f"Delete policy '{policy_name}' from PDP '{pdp_name}'?", default=False).ask():
            click.echo("Aborted.")
            return
    try:
        client.delete_pdp_policy(policy["id"])
        click.secho(f"Deleted policy '{policy_name}' from PDP '{pdp_name}'.", fg="green")
    except Exception as e:
        click.secho(f"ERROR: {e}", fg="red", bold=True, err=True)
        sys.exit(1)


@policies.command("consumer")
@click.option("--producer", required=True, help="Producer workspace name (owns the gold tables)")
@click.option("--consumer", required=True, help="Consumer workspace name")
@click.option("--json", "json_input", required=True,
              help='JSON array of TrinoTablePolicy objects (same format as the UI). '
                   'Pass [] to clear all policies for the consumer.')
@click.option("--stage", default=None, help="Stage to target. Overrides STEVE_STAGE.")
def policies_consumer(producer: str, consumer: str, json_input: str, stage: str | None):
    """Set consumer table policies on the producer PCP.

    Sends the same payload the ConsumerTrinoPolicy UI sends to workspace.updateConsumerPolicy.
    """
    import json as _json
    _, datameshx_url, dmx_token = _resolve_stage(stage)
    producer_id = _resolve_workspace_id(datameshx_url, dmx_token, producer)

    from steve_cli.auth import get_service_url, get_token
    pcp_url = get_service_url("pcp", producer_id)
    if not pcp_url:
        raise click.ClickException(
            f"No PCP URL found for workspace '{producer}'. "
            "Run 'steve login' to configure credentials."
        )
    pcp_token = get_token(producer_id)

    try:
        tables = _json.loads(json_input)
    except _json.JSONDecodeError as e:
        raise click.ClickException(f"Invalid JSON: {e}")
    if not isinstance(tables, list):
        raise click.ClickException("--json must be a JSON array of table policy objects")

    from steve_cli.policies import PolicyClient
    client = PolicyClient(endpoint=pcp_url, token=pcp_token)
    try:
        client.update_consumer_policy(producer, consumer, tables)
    except Exception as e:
        click.secho(f"ERROR: {e}", fg="red", bold=True, err=True)
        sys.exit(1)
    click.secho(
        f"✓ Consumer policy updated: {consumer} → {producer} ({len(tables)} table(s))",
        fg="green",
    )


def _extract_stp_token(pasted: str) -> str | None:
    """Return the stp_ token from a paste, handling raw tokens and base64 token-data blobs."""
    pasted = pasted.strip()
    if pasted.startswith("stp_"):
        return pasted
    import re as _re
    m = _re.search(r'(?:--token\s+)?(stp_\S+)', pasted)
    if m:
        return m.group(1)
    try:
        import base64 as _b64, json as _json
        decoded = _json.loads(_b64.b64decode(pasted + "==").decode())
        tok = decoded.get("token", "")
        if tok.startswith("stp_"):
            return tok
    except Exception:
        pass
    return None


@main.command("login")
@click.argument("workspace_names", nargs=-1, metavar="WORKSPACE_NAME ...")
@click.option("--token", default=None, help="Service principal token (stp_...) to save")
@click.option("--workspace", "workspace_id", default=None, help="Workspace ID (defaults to WORKSPACE_ID from .env)")
@click.option("--url", "base_url", default=None, help="Platform root host, e.g. jds-dev.internal.jambit.io")
@click.option("--workspace-name", "workspace_name_opt", default=None, help="Workspace name")
@click.option("--expires", "expires_at", default=None, help="Token expiry date/time (e.g. 2026-12-31 or ISO 8601). Informational only.")
@click.option("--token-data", "token_data", default=None, help="Base64-encoded JSON blob with token, url, expires, and workspaces map. Generated by the Admin UI. Supersedes all other flags.")
@click.option("--min-ttl", "min_ttl", default=None, help="Skip login if existing tokens are valid for at least this long (e.g. 30m, 2h, 1d).")
@click.option('--env-file', '-e', type=click.Path(path_type=Path), multiple=True,
              help='Path to .env file(s). Defaults to .env and .workspaces.env')
def login(workspace_names: tuple, token: str | None, workspace_id: str | None, base_url: str | None, workspace_name_opt: str | None, expires_at: str | None, token_data: str | None, min_ttl: str | None, env_file: tuple):
    """Print CLI access URLs or save a service principal token."""
    if token_data:
        import base64 as _b64, json as _json
        from steve_cli.auth import save_credentials as _save
        try:
            payload = _json.loads(_b64.b64decode(token_data).decode())
        except Exception as e:
            click.secho(f"ERROR: --token-data is not valid base64 JSON: {e}", fg="red", err=True)
            raise SystemExit(1)
        _token = payload.get("token", "")
        _url = payload.get("url")
        _expires = payload.get("expires")
        _workspaces: dict = payload.get("workspaces", {})
        if not _token.startswith("stp_"):
            click.secho("ERROR: token in --token-data must start with 'stp_'.", fg="red", err=True)
            raise SystemExit(1)
        if not _workspaces:
            click.secho("ERROR: --token-data contains no workspaces.", fg="red", err=True)
            raise SystemExit(1)
        for ws_name, ws_id in _workspaces.items():
            _save(ws_id, _token, base_url=_url, workspace_name=ws_name, expires_at=_expires)
            click.secho(f"  ✓ {ws_name} ({ws_id})", fg="green")
        click.secho(f"\nLogged in to {len(_workspaces)} workspace(s). Credentials saved to ~/.steve/credentials.json", fg="green")
        return

    def _parse_ttl(s: str) -> float:
        s = s.strip().lower()
        if s.endswith("d"): return float(s[:-1]) * 86400
        if s.endswith("h"): return float(s[:-1]) * 3600
        if s.endswith("m"): return float(s[:-1]) * 60
        if s.endswith("s"): return float(s[:-1])
        return float(s)

    # Multi-workspace batch login: steve login ws1 ws2 ws3 [--url host]
    if len(workspace_names) > 1:
        import urllib.parse as _urlparse, base64 as _b64, json as _json
        from steve_cli.auth import save_credentials as _save

        if min_ttl:
            from steve_cli.auth import get_workspaces_needing_login as _gwn
            _min_secs = _parse_ttl(min_ttl)
            _needing = _gwn(list(workspace_names), _min_secs)
            if not _needing:
                click.secho(f"All tokens valid (min-ttl {min_ttl}). No login needed.", fg="green")
                return
            _skipped = [n for n in workspace_names if n not in _needing]
            if _skipped:
                click.echo(f"Skipping {len(_skipped)} workspace(s) with valid tokens: {', '.join(_skipped)}")
            workspace_names = tuple(_needing)

        _batch_base_url = base_url
        if not _batch_base_url:
            from steve_cli.auth import get_any_valid_token as _gat
            _tok_result = _gat()
            if _tok_result:
                _, _batch_base_url = _tok_result
        if not _batch_base_url:
            raise click.ClickException(
                "Cannot determine platform host for batch login.\n"
                "  Pass --url <host> or configure a stage: steve config set stage dev <host>"
            )

        batch_param = ",".join(_urlparse.quote(n) for n in workspace_names)
        batch_url = f"https://datameshx.{_batch_base_url}/cli?batch={batch_param}#batch-login"

        click.echo(f"\nBatch login for: {', '.join(workspace_names)}\n")
        click.echo(f"  {click.style(batch_url, fg='blue', underline=True)}\n")
        click.echo("  Open the URL, click 'Create', copy the token-data blob.")
        try:
            import webbrowser as _wb
            _wb.open(batch_url)
            click.secho("  Browser opened.", fg="green")
        except Exception:
            click.secho("  Could not open browser — open the URL manually.", fg="yellow")

        _raw = click.prompt("\nPaste token-data blob").strip()
        # Accept bare blob or full "steve login --token-data <blob>" command
        import re as _re
        _m = _re.search(r'--token-data\s+(\S+)', _raw)
        _blob = _m.group(1) if _m else _raw

        try:
            payload = _json.loads(_b64.b64decode(_blob + "==").decode())
        except Exception as e:
            raise click.ClickException(f"token-data is not valid base64 JSON: {e}")

        _token = payload.get("token", "")
        _url = payload.get("url")
        _expires = payload.get("expires")
        _workspaces: dict = payload.get("workspaces", {})
        if not _token.startswith("stp_"):
            raise click.ClickException("token in token-data must start with 'stp_'.")
        if not _workspaces:
            raise click.ClickException("token-data contains no workspaces.")
        for ws_name, ws_id in _workspaces.items():
            _save(ws_id, _token, base_url=_url, workspace_name=ws_name, expires_at=_expires)
            click.secho(f"  ✓ {ws_name} ({ws_id})", fg="green")
        click.secho(f"\nLogged in to {len(_workspaces)} workspace(s). Credentials saved to ~/.steve/credentials.json", fg="green")
        return

    # Single-workspace path (unchanged behaviour)
    workspace_name_arg: str | None = workspace_names[0] if workspace_names else None

    cwd = Path.cwd()
    env_files = [Path(f) for f in env_file] if env_file else [cwd / ".env", cwd / ".workspaces.env"]
    for ef in env_files:
        load_dotenv(ef)

    # Stage names (e.g. "dev", "prod", user-defined) are environment shortcuts, not workspace names
    from steve_cli.config import get_section as _get_section
    _stages = _get_section("stage")
    _env_shortcut: str | None = None
    _env_base_url: str | None = None
    if workspace_name_arg in _stages:
        _env_shortcut = workspace_name_arg
        _env_base_url = _stages[workspace_name_arg][0]
        workspace_name_arg = None

    resolved_workspace = workspace_id or os.getenv("WORKSPACE_ID") or workspace_name_arg
    workspace_name = workspace_name_opt or os.getenv("WORKSPACE_NAME") or resolved_workspace

    # --min-ttl: skip login if the existing token is still fresh enough
    if min_ttl and resolved_workspace:
        from steve_cli.auth import _token_ttl_seconds as _tts, load_credentials as _lc
        _ws_entry = _lc().get("workspaces", {}).get(resolved_workspace, {})
        _ttl = _tts(_ws_entry.get("token", ""), _ws_entry.get("expires_at"))
        if _ttl is not None and _ttl >= _parse_ttl(min_ttl):
            click.secho(f"Token for '{workspace_name}' is still valid ({int(_ttl / 3600)}h remaining). Skipping.", fg="green")
            return

    if token:
        from steve_cli.auth import save_credentials
        if not token.startswith("stp_"):
            click.secho("Token must start with 'stp_'. Create one in the workspace CLI Access tab.", fg="red", err=True)
            raise SystemExit(1)
        if not resolved_workspace:
            resolved_workspace = "__platform__"
            workspace_name = workspace_name or "platform"
        click.echo(f"\nYou are about to log in to workspace {click.style(workspace_name, fg='cyan', bold=True)} ({resolved_workspace})")
        save_credentials(resolved_workspace, token, base_url=base_url, workspace_name=workspace_name, expires_at=expires_at)
        if base_url:
            click.echo(f"Platform: {base_url}")

        s3_endpoint: str | None = None
        if base_url:
            try:
                import urllib.request as _urlreq
                config_url = f"https://datameshx.{base_url}/api/v1/cli/config"
                req = _urlreq.Request(config_url, headers={"Authorization": f"Bearer {token}"})
                with _urlreq.urlopen(req, timeout=5) as _r:
                    import json as _json
                    cfg = _json.loads(_r.read().decode())
                    s3_endpoint = cfg.get("s3Endpoint")
            except Exception as _e:
                click.secho(f"Could not fetch platform config (s3Endpoint will use .env fallback): {_e}", fg="yellow", err=True)

        if s3_endpoint:
            save_credentials(resolved_workspace, token, base_url=base_url, workspace_name=workspace_name, expires_at=expires_at, s3_endpoint=s3_endpoint)
            click.echo(f"S3 endpoint: {s3_endpoint}")

        click.secho(f"Logged in. Credentials saved to ~/.steve/credentials.json", fg="green")
        return

    if not resolved_workspace and not _env_shortcut:
        click.secho("WORKSPACE_ID is not set. Source your .env file or pass --workspace.", fg="yellow")
        raise SystemExit(1)

    # If the workspace identifier looks like a name (not a UUID), try to resolve it via the API
    import re as _re
    _uuid_pattern = _re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', _re.I)
    _resolved_via_api = False
    _resolved_base_url: str | None = None
    if resolved_workspace and not _uuid_pattern.match(resolved_workspace):
        from steve_cli.auth import get_any_valid_token as _gat
        import urllib.request as _urlreq2, json as _json2
        _tok_result = _gat()
        if _tok_result:
            _tok, _burl = _tok_result
            try:
                _req = _urlreq2.Request(
                    f"https://datameshx.{_burl}/api/v1/workspaces",
                    headers={"Authorization": f"Bearer {_tok}"},
                )
                with _urlreq2.urlopen(_req, timeout=5) as _r:
                    _ws_data = _json2.loads(_r.read().decode())
                _match = next(
                    (w for w in _ws_data.get("workspaces", []) if w.get("name", "").lower() == resolved_workspace.lower()),
                    None
                )
                if _match:
                    resolved_workspace = _match["id"]
                    if not workspace_name:
                        workspace_name = _match.get("name", resolved_workspace)
                    if not base_url:
                        base_url = _burl
                    _resolved_via_api = True
                    _resolved_base_url = _burl
            except Exception:
                pass  # fall through to URL display with the name as-is

    dev_url = f"https://datameshx.jds-dev.internal.jambit.io/workspaces/{resolved_workspace}?tab=cli"
    prod_url = f"https://datameshx.jds.internal.jambit.io/workspaces/{resolved_workspace}?tab=cli"

    _login_label = workspace_name or _env_shortcut or "platform"
    click.echo(f"\nLogging in to {click.style(_login_label, fg='cyan', bold=True)}:\n")

    if _resolved_via_api and _resolved_base_url:
        # Workspace name was resolved to a UUID — use the same interactive browser+paste flow
        # as the stage shortcut path, targeting the stage that resolved the name.
        _target_base = _resolved_base_url
        _target_url = f"https://datameshx.{_target_base}/workspaces/{resolved_workspace}?tab=cli"
        click.echo(f"  {click.style(_target_url, fg='blue', underline=True)}\n")
        try:
            import webbrowser as _wb
            _wb.open(_target_url)
            click.secho("  Browser opened.", fg="green")
        except Exception:
            click.secho("  Could not open browser — open the URL manually.", fg="yellow")
        _pasted = _extract_stp_token(click.prompt("\nPaste your token or token-data blob").strip())
        if not _pasted:
            click.secho(
                "Could not find a token. Expected 'stp_...' or the base64 token-data blob from the Admin UI.\n"
                "Alternatively run: steve login --token-data <blob>",
                fg="red", err=True,
            )
            raise SystemExit(1)
        from steve_cli.auth import save_credentials as _sc2
        _s3: str | None = None
        try:
            import urllib.request as _urlreq4, json as _json4
            _cfg_req = _urlreq4.Request(
                f"https://datameshx.{_target_base}/api/v1/cli/config",
                headers={"Authorization": f"Bearer {_pasted}"},
            )
            with _urlreq4.urlopen(_cfg_req, timeout=5) as _cr:
                _s3 = _json4.loads(_cr.read().decode()).get("s3Endpoint")
        except Exception:
            pass
        _sc2(resolved_workspace, _pasted, base_url=_target_base,
             workspace_name=workspace_name, s3_endpoint=_s3)
        click.secho("\nLogged in. Credentials saved to ~/.steve/credentials.json", fg="green")
        return

    if _env_shortcut and _env_base_url:
        _target_base = _env_base_url
        _target_url = (
            f"https://datameshx.{_target_base}/workspaces/{resolved_workspace}?tab=cli"
            if resolved_workspace
            else f"https://datameshx.{_target_base}/cli"
        )
        click.echo(f"  {click.style(_target_url, fg='blue', underline=True)}\n")
        try:
            import webbrowser as _wb
            _wb.open(_target_url)
            click.secho("  Browser opened.", fg="green")
        except Exception:
            click.secho("  Could not open browser — open the URL manually.", fg="yellow")
        _pasted = _extract_stp_token(click.prompt("\nPaste your token or token-data blob").strip())
        if not _pasted:
            click.secho(
                "Could not find a token. Expected 'stp_...' or the base64 token-data blob from the Admin UI.\n"
                "Alternatively run: steve login --token-data <blob>",
                fg="red", err=True,
            )
            raise SystemExit(1)
        from steve_cli.auth import save_credentials as _sc2
        _s3: str | None = None
        try:
            import urllib.request as _urlreq4, json as _json4
            _cfg_req = _urlreq4.Request(
                f"https://datameshx.{_target_base}/api/v1/cli/config",
                headers={"Authorization": f"Bearer {_pasted}"},
            )
            with _urlreq4.urlopen(_cfg_req, timeout=5) as _cr:
                _s3 = _json4.loads(_cr.read().decode()).get("s3Endpoint")
        except Exception:
            pass
        _save_ws_id = resolved_workspace or "__platform__"
        _save_ws_name = workspace_name or "platform"
        _sc2(_save_ws_id, _pasted, base_url=_target_base, workspace_name=_save_ws_name, s3_endpoint=_s3)
        click.secho("\nLogged in. Credentials saved to ~/.steve/credentials.json", fg="green")
        return

    click.echo(f"  Dev:  {click.style(dev_url, fg='blue', underline=True)}")
    click.echo(f"  Prod: {click.style(prod_url, fg='blue', underline=True)}")
    click.echo("\nOpen the URL, copy the token, then run:")
    click.echo(f"  {click.style('steve login --token stp_...', fg='green')}\n")


@main.command("logout")
@click.option("--workspace", "workspace_id", default=None, help="Workspace ID to log out of (defaults to all)")
@click.option('--env-file', '-e', type=click.Path(path_type=Path), multiple=True)
def logout(workspace_id: str | None, env_file: tuple):
    """Remove saved CLI credentials."""
    from steve_cli.auth import clear_credentials
    cwd = Path.cwd()
    env_files = [Path(f) for f in env_file] if env_file else [cwd / ".env", cwd / ".workspaces.env"]
    for ef in env_files:
        load_dotenv(ef)
    resolved_workspace = workspace_id or os.getenv("WORKSPACE_ID")
    clear_credentials(resolved_workspace)
    if resolved_workspace:
        click.secho(f"Credentials removed for workspace {resolved_workspace}.", fg="green")
    else:
        click.secho("All credentials removed.", fg="green")


@main.command("status")
@click.option('--env-file', '-e', type=click.Path(path_type=Path), multiple=True,
              help='Path to .env file(s). Defaults to .env and .workspaces.env')
@click.option('--no-check', is_flag=True, default=False, help='Skip connectivity checks.')
def status(env_file: tuple, no_check: bool):
    """Show current steve-cli environment, storage paths, and connectivity."""
    import importlib.metadata
    import urllib.request

    cwd = Path.cwd()
    env_files = [Path(f) for f in env_file] if env_file else [cwd / ".env", cwd / ".workspaces.env"]
    for ef in env_files:
        load_dotenv(ef)

    try:
        version = importlib.metadata.version("steve-cli")
    except Exception:
        version = "unknown"

    def _section(title: str) -> None:
        click.echo(f"\n{click.style(f'━━ {title} ', fg='bright_black')}{'━' * max(0, 48 - len(title))}")

    def _row(label: str, value: str, value_color: str = "white") -> None:
        click.echo(f"  {click.style(label.ljust(14), fg='bright_black')}  {click.style(value, fg=value_color)}")

    def _check(label: str, url: str, timeout: int = 2, token: str = "", suffix: str = "") -> None:
        if no_check:
            _row(label, "(skipped)", "bright_black")
            return
        try:
            req = urllib.request.Request(url)
            if token:
                req.add_header("Authorization", f"Bearer {token}")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                _row(label, f"✓ reachable  ({url}){suffix}", "green")
                return r.read()
        except urllib.error.HTTPError:
            _row(label, f"✓ reachable  ({url}){suffix}", "green")
        except Exception as e:
            _row(label, f"✗ unreachable  ({url}){suffix}: {e}", "red")

    click.echo(f"\n{click.style('●', fg='green')} Steve CLI {click.style('v' + version, fg='cyan', bold=True)}")

    from steve_cli.storage.branch import get_branch_prefix
    import subprocess as _sp

    branch = get_branch_prefix()
    steve_branch_env = os.getenv("STEVE_BRANCH", "").strip()
    gh_head = os.getenv("GITHUB_HEAD_REF", "").strip() or os.getenv("GITHUB_REF_NAME", "").strip()
    if steve_branch_env:
        branch_source = f"STEVE_BRANCH={steve_branch_env!r}"
    elif gh_head:
        branch_source = f"GITHUB env ({gh_head})"
    else:
        try:
            r = _sp.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=3)
            branch_source = "git" if r.returncode == 0 and r.stdout.strip() else "fallback"
        except Exception:
            branch_source = "fallback"

    workspace_id = os.getenv("WORKSPACE_ID", "")
    workspace_name = os.getenv("WORKSPACE_NAME", "")
    session = os.getenv("SESSION_NAME", "") or socket.gethostname()

    from steve_cli.auth import _get_workspace_entry, get_service_url
    import datetime as _dt
    entry = _get_workspace_entry(workspace_id or None)
    token = entry.get("token", "")
    expires_at = entry.get("expires_at", "")
    if token:
        expiry_warn = False
        token_expired = False
        expiry_str = ", expires never" if not expires_at else ""
        if expires_at:
            try:
                exp = _dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                now = _dt.datetime.now(_dt.timezone.utc) if exp.tzinfo else _dt.datetime.now()
                delta = exp - now
                total_seconds = int(delta.total_seconds())
                if total_seconds < 0:
                    s = abs(total_seconds)
                    if s < 3600:
                        ago = f"{s // 60}m ago"
                    elif s < 86400:
                        ago = f"{s // 3600}h ago"
                    else:
                        ago = f"{s // 86400}d ago"
                    expiry_str = f", expired {ago}"
                    expiry_warn = True
                    token_expired = True
                elif total_seconds < 3600:
                    expiry_str = f", expires in {total_seconds // 60}m ⚠"
                    expiry_warn = True
                elif total_seconds < 86400:
                    expiry_str = f", expires in {total_seconds // 3600}h ⚠"
                    expiry_warn = True
                elif delta.days <= 7:
                    expiry_str = f", expires in {delta.days}d ⚠"
                    expiry_warn = True
                else:
                    expiry_str = f", expires {exp.strftime('%Y-%m-%d %H:%M')}"
            except Exception:
                expiry_str = f", expires {expires_at}"
        token_display = f"✓ logged in  (stp_***{token[-4:]}{expiry_str})"
        token_color = "yellow" if expiry_warn else "green"
    else:
        token_display = "✗ not logged in — run: steve login"
        token_color = "yellow"

    _section("Identity")
    _row("Branch", f"{branch}  ({branch_source})", "cyan")
    _row("Workspace ID", workspace_id or "(not set)", "white" if workspace_id else "yellow")
    _row("Workspace", workspace_name or "(not set)", "white" if workspace_name else "yellow")
    _row("Session", session, "white")
    if token and not no_check:
        _base_url = entry.get("base_url", "")
        if _base_url:
            try:
                _req = urllib.request.Request(
                    f"https://datameshx.{_base_url}/api/v1/cli/config",
                    headers={"Authorization": f"Bearer {token}"},
                )
                with urllib.request.urlopen(_req, timeout=4) as _r:
                    _r.read()
                if token_expired:
                    _row("Auth", f"✗ token expired  (stp_***{token[-4:]}{expiry_str}) — run: steve login", "red")
                else:
                    _row("Auth", f"✓ token valid  (stp_***{token[-4:]}{expiry_str})", "green" if not expiry_warn else "yellow")
            except urllib.error.HTTPError as _e:
                if _e.code == 401:
                    _row("Auth", f"✗ token invalid/revoked  (stp_***{token[-4:]}{expiry_str})", "red")
                else:
                    if token_expired:
                        _row("Auth", f"✗ token expired  (stp_***{token[-4:]}{expiry_str}) — run: steve login", "red")
                    else:
                        _row("Auth", f"✓ token valid  (stp_***{token[-4:]}{expiry_str})", "green" if not expiry_warn else "yellow")
            except Exception as _e:
                _row("Auth", f"{token_display}  (validation failed: {_e})", token_color)
        else:
            _row("Auth", token_display, token_color)
    else:
        _row("Auth", token_display, token_color)

    tiers = ["bronze", "silver", "gold"]
    s3_rows = []
    for tier in tiers:
        tier_up = tier.upper()
        bucket = os.getenv(f"{tier_up}_BUCKET", "")
        if bucket:
            s3_rows.append((f"S3 {tier}", f"s3://{bucket}/_store/{branch}/"))
    for ws in _detect_workspaces():
        for tier in tiers:
            bucket = os.getenv(f"{ws}_BUCKET_{tier.upper()}", "")
            if bucket:
                s3_rows.append((f"S3 {ws.lower()}/{tier}", f"s3://{bucket}/_store/{branch}/"))

    _section("Storage Paths")
    if s3_rows:
        for label, path in s3_rows:
            _row(label, path, "cyan")
    else:
        _row("S3", "(no bucket env vars found)", "yellow")
    _row("Iceberg base", f"_iceberg/{branch}/", "cyan")

    trino_endpoint = get_service_url("trino", workspace_id or None)
    resolved_workspace = workspace_name or workspace_id or ""
    trino_catalog = os.getenv("TRINO_CATALOG", "minio")
    trino_schema_explicit = os.getenv("TRINO_SCHEMA", "")

    _section("Trino")
    if trino_endpoint:
        _row("Endpoint", trino_endpoint, "cyan")
    else:
        _row("Endpoint", "✗ not configured (login required)", "yellow")
    _row("Catalog", trino_catalog, "white")
    for tier in tiers:
        if trino_schema_explicit:
            schema = trino_schema_explicit
        elif resolved_workspace:
            schema = branch
        else:
            schema = f"(workspace not set — set WORKSPACE_NAME)"
        _row(f"Schema {tier}", schema, "cyan" if resolved_workspace or trino_schema_explicit else "yellow")
        if trino_schema_explicit:
            break

    lakekeeper = os.getenv("LAKEKEEPER_ENDPOINT", "") or get_service_url("lakekeeper", workspace_id or None)

    _section("Connectivity")
    _cred_s3 = entry.get("s3_endpoint", "")
    _env_s3 = os.getenv("S3_ENDPOINT", "")
    if _cred_s3:
        s3_endpoint = _cred_s3
        s3_source = "credentials"
    elif _env_s3:
        s3_endpoint = _env_s3
        s3_source = "S3_ENDPOINT env"
    else:
        s3_endpoint = "http://localhost:9000"
        s3_source = "default"
    _check("S3 endpoint", s3_endpoint, suffix=f"  (from {s3_source})")
    if trino_endpoint:
        if no_check:
            _row("Trino", "(skipped)", "bright_black")
        else:
            try:
                import json as _json
                req = urllib.request.Request(f"{trino_endpoint}/v1/info")
                if token:
                    req.add_header("Authorization", f"Bearer {token}")
                req.add_header("X-Trino-User", os.getenv("TRINO_USER", "admin"))
                with urllib.request.urlopen(req, timeout=3) as r:
                    info = _json.loads(r.read())
                version_str = info.get("nodeVersion", {}).get("version", "?")
                state = info.get("state", "?")
                uptime = info.get("uptime", "")
                detail = f"v{version_str} {state.lower()}" + (f", up {uptime}" if uptime else "")
                _row("Trino", f"✓ reachable  ({detail})  {trino_endpoint}", "green")
            except Exception as e:
                _row("Trino", f"✗ unreachable: {e}", "red")
    else:
        _row("Trino", "✗ not configured", "yellow")
    if lakekeeper:
        _check("Lakekeeper", f"{lakekeeper}/catalog/v1/config")
    else:
        _row("Lakekeeper", "(not configured — set LAKEKEEPER_ENDPOINT or login with --url)", "bright_black")

    _section("Environment")
    for ef in env_files:
        state = "✓ found" if ef.exists() else "✗ missing"
        color = "green" if ef.exists() else "bright_black"
        _row(ef.name, state, color)
    _row("STEVE_BRANCH", repr(steve_branch_env) if steve_branch_env else "(not set — auto-detected)", "white" if steve_branch_env else "bright_black")
    detected_ws = _detect_workspaces()
    if detected_ws:
        _row("Upstream ws", ", ".join(detected_ws), "white")
    click.echo()


@main.command("upgrade")
def upgrade():
    """Upgrade steve-cli to the latest version."""
    click.echo(f"⬆️  Upgrading {click.style('steve-cli', fg='blue', bold=True)}...")
    result = subprocess.run(
        ["uv", "add", "steve-cli", "--upgrade-package", "steve-cli"],
        env=os.environ.copy(),
        check=False,
    )
    if result.returncode != 0:
        sys.exit(result.returncode)
    click.echo("🔒 Syncing lockfile...")
    sync = subprocess.run(["uv", "sync"], env=os.environ.copy(), check=False)
    sys.exit(sync.returncode)


@main.command("completions")
@click.argument("shell", required=False, type=click.Choice(["bash", "zsh", "fish"]), default=None)
def completions(shell: str | None):
    """Print the shell completion setup command.

    Pipe to your shell's eval or source it once, then add it to your profile.

    \b
    Examples:
      eval "$(steve completions bash)"
      eval "$(steve completions zsh)"
      steve completions fish | source
    """
    if not shell:
        import os as _os
        shell = _os.environ.get("SHELL", "").split("/")[-1]
        if shell not in ("bash", "zsh", "fish"):
            raise click.ClickException(
                "Could not detect shell. Pass it explicitly: steve completions [bash|zsh|fish]"
            )
    click.echo(f'eval "$(_STEVE_COMPLETE={shell}_source steve)"')


from steve_cli.ontology import ontology
from steve_cli.vkg import vkg
main.add_command(ontology)
main.add_command(vkg)


# ---------------------------------------------------------------------------
# steve import
# ---------------------------------------------------------------------------

def _import_sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@main.command("import")
@click.argument("pattern", metavar="FILE_OR_GLOB")
@click.option("--table", "-t", default=None, help="Table name (default: filename stem)")
@click.option("--tier", default="bronze", type=click.Choice(["bronze", "silver", "gold"]),
              show_default=True, help="Storage tier")
@click.option("--sheet", default=None,
              help="Sheet name or 0-based index for Excel files (default: first sheet)")
@click.option("--workspace", "-w", "workspace_name", default=None,
              help="Workspace name. Reads token from ~/.steve/credentials.json. Overrides WORKSPACE_ID from .env.")
@click.option("--append", "do_append", is_flag=True, default=False,
              help="Append rows regardless of lock file hash check")
@click.option("--force", is_flag=True, default=False,
              help="Skip hash check and replace table unconditionally")
@click.option("--dry-run", is_flag=True, default=False,
              help="Print inferred schema and target path without writing")
@click.option("--env-file", "-e", type=click.Path(path_type=Path), multiple=True,
              help="Path to .env file(s). Defaults to .env and .workspaces.env")
@click.option("--remote-lock", is_flag=True, default=False,
              help="Store the import lock file in S3 (shared across machines) instead of locally. Required for cron jobs.")
def import_cmd(
    pattern: str, table: str | None, tier: str, sheet: str | None,
    workspace_name: str | None, do_append: bool, force: bool, dry_run: bool,
    env_file: tuple, remote_lock: bool,
):
    """Import a local file into an Iceberg table.

    Reads CSV, Excel (xlsx/xls), Parquet, JSON/JSONL and registers the data
    as an Iceberg table via Lakekeeper. Supports glob patterns:

      steve import 'exports/**/*.csv'

    Hash-based idempotency via .steve-imports.lock: re-importing an unchanged
    file is a no-op. Use --force to replace regardless, or --append to add rows.
    """
    import json as _json
    import re
    import tempfile

    cwd = Path.cwd()
    _env_files = [Path(f) for f in env_file] if env_file else [cwd / ".env", cwd / ".workspaces.env"]
    for ef in _env_files:
        load_dotenv(ef)

    # Resolve --workspace flag → set WORKSPACE_ID/WORKSPACE_NAME env vars
    if workspace_name:
        from steve_cli.auth import load_credentials as _load_creds
        _creds = _load_creds()
        _ws_id: str | None = None
        _ws_entry: dict = {}
        for _id, _entry in _creds.get("workspaces", {}).items():
            if _entry.get("workspace_name", "").lower() == workspace_name.lower():
                _ws_id = _id
                _ws_entry = _entry
                break
        if not _ws_id:
            click.secho(
                f"Workspace '{workspace_name}' not found in ~/.steve/credentials.json.\n"
                f"Run: steve login {workspace_name}",
                fg="red", err=True,
            )
            sys.exit(1)
        os.environ["WORKSPACE_ID"] = _ws_id
        os.environ["WORKSPACE_NAME"] = _ws_entry.get("workspace_name", workspace_name)
        if _ws_entry.get("s3_endpoint"):
            os.environ.setdefault("S3_ENDPOINT", _ws_entry["s3_endpoint"])

    # Expand glob → list of Path objects
    _candidate = Path(pattern)
    if _candidate.is_file():
        files = [_candidate]
    else:
        files = sorted(Path(".").glob(pattern))
        if not files:
            click.secho(f"No files matched: {pattern!r}", fg="red", err=True)
            sys.exit(1)

    # Multi-file: always import each file into its own table independently.
    if len(files) > 1:
        if table:
            click.secho(
                "--table is only valid for a single file. With a glob, each file gets its own table name from the filename stem.",
                fg="red", err=True,
            )
            sys.exit(1)
        _ctx = click.get_current_context()
        _any_failed = False
        for _f in files:
            try:
                _ctx.invoke(
                    import_cmd,
                    pattern=str(_f),
                    table=None,
                    tier=tier,
                    sheet=sheet,
                    workspace_name=None,  # already resolved in os.environ
                    do_append=do_append,
                    force=force,
                    dry_run=dry_run,
                    env_file=(),
                    remote_lock=remote_lock,
                )
            except SystemExit as _e:
                if _e.code != 0:
                    _any_failed = True
        sys.exit(1 if _any_failed else 0)

    # Derive table name from stem if not given
    table_name = table or re.sub(r"[^a-z0-9]+", "_", files[0].stem.lower()).strip("_")

    # Compute file hashes for idempotency
    file_hashes = {str(f): _import_sha256(f) for f in files}

    # Load lock file (local or S3-backed)
    lock_file = cwd / ".steve-imports.lock"
    _ws_key = os.getenv("WORKSPACE_NAME") or os.getenv("WORKSPACE_ID") or "default"
    lock_key = f"{_ws_key}:{table_name}"
    lock_data: dict = {}
    if remote_lock:
        try:
            from steve_cli.storage.s3 import S3Storage as _S3Lock
            _s3_lock = _S3Lock(tier=tier)
            lock_data = _json.loads(_s3_lock.get_bytes(".steve-imports.lock"))
        except Exception:
            lock_data = {}
    elif lock_file.exists():
        try:
            lock_data = _json.loads(lock_file.read_text())
        except Exception:
            lock_data = {}

    stored = lock_data.get(lock_key, {})
    mode = "append" if do_append else "replace"

    if not do_append and not force:
        if stored and all(stored.get(p) == h for p, h in file_hashes.items()):
            click.secho(
                f"✓ {table_name} already up to date (hash unchanged). Use --force to reimport.",
                fg="green",
            )
            sys.exit(0)

    # Read each file into an Arrow table
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        click.secho("pyarrow is required. Install: uv add pyarrow", fg="red", err=True)
        sys.exit(1)

    def _read_arrow(path: Path) -> "pa.Table":
        _sfx = path.suffix.lower()
        if _sfx == ".parquet":
            return pq.read_table(str(path))
        try:
            import pandas as pd
        except ImportError:
            click.secho(
                "pandas is required for this format. Install: uv add 'steve-cli[pandas]'",
                fg="red", err=True,
            )
            sys.exit(1)
        if _sfx in (".xlsx", ".xls"):
            try:
                _sheet_arg = int(sheet) if sheet and str(sheet).isdigit() else (sheet or 0)
                df = pd.read_excel(str(path), sheet_name=_sheet_arg, engine="openpyxl")
            except ImportError:
                click.secho("openpyxl is required for Excel. Install: uv add openpyxl", fg="red", err=True)
                sys.exit(1)
        elif _sfx in (".json", ".jsonl"):
            try:
                df = pd.read_json(str(path), lines=True)
            except ValueError:
                df = pd.read_json(str(path))
        else:
            df = pd.read_csv(str(path))
        df.columns = [
            re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_")
            for c in df.columns
        ]
        return pa.Table.from_pandas(df, preserve_index=False)

    arrow_tables = [_read_arrow(f) for f in files]

    if len(arrow_tables) > 1:
        base_schema = arrow_tables[0].schema
        for i, _tbl in enumerate(arrow_tables[1:], 1):
            if _tbl.schema != base_schema:
                diff = set(base_schema.names) ^ set(_tbl.schema.names)
                click.secho(
                    f"Schema mismatch between {files[0].name} and {files[i].name}. "
                    f"Differing columns: {', '.join(sorted(diff)) or '(types differ)'}",
                    fg="red", err=True,
                )
                sys.exit(1)
        arrow_table = pa.concat_tables(arrow_tables)
    else:
        arrow_table = arrow_tables[0]

    # Dry run
    if dry_run:
        from steve_cli.storage.trino import TrinoStorage as _TS
        _ts = _TS(tier=tier)
        click.echo(f"\nDry run — nothing will be written.\n")
        click.echo(f"  Table  : {_ts.catalog}.{_ts.schema}.{table_name}")
        click.echo(f"  Tier   : {tier}")
        click.echo(f"  Mode   : {mode}")
        click.echo(f"  Rows   : {len(arrow_table)}")
        click.echo(f"  Files  : {', '.join(str(f) for f in files)}")
        click.echo(f"\nSchema:")
        for _field in arrow_table.schema:
            click.echo(f"  {_field.name:32s} {_field.type}")
        click.echo()
        sys.exit(0)

    # Write to temp Parquet then upload via put_file (streams via multipart upload)
    with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as _tmp:
        _tmp_path = _tmp.name
    try:
        pq.write_table(arrow_table, _tmp_path)

        _label = f"{len(files)} file(s)" if len(files) > 1 else files[0].name
        click.echo(f"Importing {_label} → {tier}/{table_name} ({len(arrow_table)} rows, mode={mode})...")

        try:
            from steve_cli.storage.trino import TrinoStorage
            _storage = TrinoStorage(tier=tier)
            _storage.put_file(_tmp_path, table_name, mode=mode)
        except OSError as e:
            click.secho(f"✗ Import failed: {e}", fg="red", err=True)
            sys.exit(1)
    finally:
        Path(_tmp_path).unlink(missing_ok=True)

    # Lineage (best-effort)
    try:
        from steve_cli.lineage.collector import make_session as _ms
        _lsession = _ms(
            namespace=os.getenv("WORKSPACE_NAME", "unknown"),
            job_name=f"import.{table_name}",
            provider=None,
            enabled=True,
        )
        _lsession.start()
        _lsession.complete()
    except Exception:
        pass

    # Persist hashes to lock file (local or S3-backed)
    lock_data[lock_key] = file_hashes
    try:
        if remote_lock:
            _s3_lock.put_bytes(_json.dumps(lock_data, indent=2).encode(), ".steve-imports.lock")
        else:
            lock_file.write_text(_json.dumps(lock_data, indent=2))
    except Exception:
        pass

    click.secho(f"✓ Imported {len(arrow_table)} rows → {tier}/{table_name}", fg="green")

# Short aliases — registered after all groups are defined
def _register_aliases():
    main.add_command(workspace_group, name="ws")
    main.add_command(ontology,        name="o")
    main.add_command(policies,        name="p")


# ---------------------------------------------------------------------------
# workspace commands
# ---------------------------------------------------------------------------

def _resolve_stage(stage_override=None):
    """Return (stage_label, datameshx_url, token).

    Priority: --stage flag > STEVE_STAGE env > config stage.current > first valid token.
    Falls back to old behavior if no stage is configured, with an advisory tip.
    """
    from steve_cli.config import get_active_base_url, get_active_stage, get_value
    from steve_cli.auth import get_token_for_base_url, get_any_valid_token

    if stage_override:
        url = get_value("stage", stage_override)
        if not url:
            raise click.ClickException(
                f"Unknown stage '{stage_override}'. Run 'steve config ls stage' to see available stages."
            )
        base_url = url
        label = stage_override
    else:
        base_url = get_active_base_url()
        label = get_active_stage() or base_url

    if base_url:
        result = get_token_for_base_url(base_url)
        if not result:
            click.secho(
                f"No valid credentials for stage '{label}'. Run: steve login {label}",
                fg="red", err=True,
            )
            raise SystemExit(1)
        token, _ = result
    else:
        result = get_any_valid_token()
        if not result:
            click.secho(
                "No valid credentials found. Run: steve login dev",
                fg="red", err=True,
            )
            raise SystemExit(1)
        token, base_url = result
        label = base_url
        click.secho(
            "Tip: set a default stage with 'steve config set defaults stage dev' to avoid ambiguity.",
            fg="yellow", err=True,
        )

    return label, f"https://datameshx.{base_url}", token


@main.group("workspace")
def workspace_group():
    """Manage workspaces: list existing workspaces or create new ones."""
    pass


@workspace_group.command("ls")
@click.option("--stage", default=None, help="Stage to query (e.g. dev, prod). Overrides STEVE_STAGE.")
def workspace_ls(stage):
    """List all workspaces accessible with your credentials."""
    import time as _time
    import urllib.request as _urlreq
    import urllib.error as _urlerr
    import json as _json
    from steve_cli.auth import load_credentials, _is_token_valid

    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}]", fg="cyan", err=True)
    local_ws = load_credentials().get("workspaces", {})

    try:
        req = _urlreq.Request(
            f"{datameshx_url}/api/v1/workspaces",
            headers={"Authorization": f"Bearer {token}"},
        )
        with _urlreq.urlopen(req, timeout=10) as resp:
            data = _json.loads(resp.read().decode())
    except _urlerr.HTTPError as e:
        click.secho(f"Failed to list workspaces: HTTP {e.code} {e.reason}", fg="red", err=True)
        raise SystemExit(1)
    except Exception as e:
        click.secho(f"Failed to list workspaces: {e}", fg="red", err=True)
        raise SystemExit(1)

    workspaces = data.get("workspaces", [])
    if not workspaces:
        click.echo("No workspaces found.")
        return

    click.echo(f"\n{'Name':<30} {'ID':<24} {'Owner':<35} {''}".rstrip())
    click.echo("-" * 95)
    for ws in workspaces:
        ws_id = ws.get("id", "")
        name = ws.get("name", "")
        owner = ws.get("owner", "")
        ws_entry = local_ws.get(ws_id)
        if ws_entry:
            ws_token = ws_entry.get("token", "")
            if _is_token_valid(ws_token, ws_entry.get("expires_at")):
                # Compute time-to-expiry from JWT payload if available
                _status_label = "● logged in"
                try:
                    import base64 as _b64
                    _parts = ws_token[4:].split(".")
                    _payload = _json.loads(_b64.urlsafe_b64decode(_parts[1] + "=" * (-len(_parts[1]) % 4)))
                    _secs = int(_payload.get("exp", 0)) - int(_time.time())
                    if _secs > 0:
                        _days = _secs // 86400
                        _hrs = (_secs % 86400) // 3600
                        _status_label = f"● expires in {_days}d {_hrs}h" if _days else f"● expires in {_hrs}h"
                except Exception:
                    pass
                _status = click.style(_status_label, fg="green")
            else:
                _status = click.style("● expired", fg="red")
        else:
            _status = "○"
        click.echo(f"{name:<30} {ws_id:<24} {owner:<35} {_status}")
    click.echo()


@workspace_group.command("templates")
@click.option("--stage", default=None, help="Stage to query (e.g. dev, prod). Overrides STEVE_STAGE.")
def workspace_templates(stage):
    """List available workspace templates."""
    import urllib.request as _urlreq
    import urllib.parse as _urlparse
    import json as _json

    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}]", fg="cyan", err=True)

    try:
        params = _urlparse.urlencode({"input": _json.dumps({"json": None})})
        req = _urlreq.Request(
            f"{datameshx_url}/trpc/templates?{params}",
            headers={"Authorization": f"Bearer {token}"},
        )
        with _urlreq.urlopen(req, timeout=10) as resp:
            body = _json.loads(resp.read().decode())
        templates = body.get("result", {}).get("data", {}).get("json", []) or []
    except Exception as e:
        click.secho(f"Failed to fetch templates: {e}", fg="red", err=True)
        raise SystemExit(1)

    if not templates:
        click.secho("No templates available.", fg="yellow")
        return

    click.echo(f"{'ID':<36}  {'Name'}")
    click.echo("-" * 60)
    for t in templates:
        tid = t.get("id", "")
        tname = t.get("name", "")
        click.echo(f"{tid:<36}  {tname}")


def _resolve_workspace_id(datameshx_url: str, token: str, name_or_id: str) -> str:
    """Return workspace UUID for a given name or UUID. Raises ClickException if not found."""
    import re
    import urllib.request as _urlreq
    import json as _json

    _UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
    if _UUID_RE.match(name_or_id):
        return name_or_id

    req = _urlreq.Request(
        f"{datameshx_url}/api/v1/workspaces",
        headers={"Authorization": f"Bearer {token}"},
    )
    with _urlreq.urlopen(req, timeout=10) as resp:
        data = _json.loads(resp.read().decode())
    matches = [w for w in data.get("workspaces", []) if w.get("name") == name_or_id]
    if not matches:
        raise click.ClickException(f"No workspace found with name '{name_or_id}'. Use 'steve workspace ls' to see available workspaces.")
    if len(matches) > 1:
        ids = ", ".join(w["id"] for w in matches)
        raise click.ClickException(f"Multiple workspaces named '{name_or_id}': {ids}. Pass the UUID directly.")
    return matches[0]["id"]


def _trpc_mutation(datameshx_url: str, token: str, procedure: str, input_data: dict) -> dict:
    """POST to a tRPC mutation endpoint and return the parsed result."""
    import urllib.request as _urlreq
    import urllib.error as _urlerr
    import json as _json

    payload = _json.dumps({"json": input_data}).encode()
    req = _urlreq.Request(
        f"{datameshx_url}/trpc/{procedure}",
        data=payload,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _urlreq.urlopen(req, timeout=30) as resp:
            return _json.loads(resp.read().decode())
    except _urlerr.HTTPError as e:
        body = e.read().decode()
        try:
            msg = _json.loads(body)[0].get("error", {}).get("message", body)
        except Exception:
            msg = body
        raise click.ClickException(f"HTTP {e.code}: {msg}")


@workspace_group.command("deactivate")
@click.argument("workspace")
@click.option("--stage", default=None, help="Stage to target (e.g. dev, prod). Overrides STEVE_STAGE.")
@click.option("--ignore-not-found", is_flag=True, help="Exit 0 silently if the workspace does not exist.")
def workspace_deactivate(workspace: str, stage, ignore_not_found: bool):
    """Set a workspace to inactive (soft disable). You must be the owner.

    WORKSPACE can be a workspace name or UUID.
    """
    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}]", fg="cyan", err=True)

    ws_id = _resolve_workspace_id(datameshx_url, token, workspace)
    try:
        _trpc_mutation(datameshx_url, token, "deactivateWorkspace", {"id": ws_id})
    except click.ClickException as e:
        if ignore_not_found and "404" in str(e):
            return
        raise
    click.secho(f"Workspace {workspace!r} is now inactive.", fg="yellow")


@workspace_group.command("reactivate")
@click.argument("workspace")
@click.option("--stage", default=None, help="Stage to target (e.g. dev, prod). Overrides STEVE_STAGE.")
def workspace_reactivate(workspace: str, stage):
    """Reactivate an inactive workspace. You must be the owner.

    WORKSPACE can be a workspace name or UUID.
    """
    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}]", fg="cyan", err=True)

    ws_id = _resolve_workspace_id(datameshx_url, token, workspace)
    _trpc_mutation(datameshx_url, token, "reactivateWorkspace", {"id": ws_id})
    click.secho(f"Workspace {workspace!r} is now active.", fg="green")


@workspace_group.command("rm")
@click.argument("workspace")
@click.option("--force", is_flag=True, help="Skip confirmation prompt.")
@click.option("--stage", default=None, help="Stage to target (e.g. dev, prod). Overrides STEVE_STAGE.")
@click.option("--ignore-not-found", is_flag=True, help="Exit 0 silently if the workspace does not exist.")
def workspace_rm(workspace: str, force: bool, stage, ignore_not_found: bool):
    """Permanently delete a workspace. The workspace must be inactive first.

    WORKSPACE can be a workspace name or UUID.
    Use 'steve workspace deactivate <name|id>' before deleting.
    """
    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}]", fg="cyan", err=True)

    ws_id = _resolve_workspace_id(datameshx_url, token, workspace)

    if not force:
        click.secho("This will permanently delete the workspace and all its data.", fg="red")
        click.confirm(f"Delete workspace {workspace!r}?", abort=True)

    try:
        _trpc_mutation(datameshx_url, token, "deleteWorkspace", {"id": ws_id})
    except click.ClickException as e:
        if ignore_not_found and "404" in str(e):
            return
        raise
    click.secho(f"Workspace {workspace!r} deleted.", fg="red", bold=True)


def _find_workspace_by_name(datameshx_url: str, token: str, name: str) -> dict:
    """Fetch the workspace entry matching *name* from /api/v1/workspaces."""
    import urllib.request as _urlreq
    import urllib.error as _urlerr
    import json as _json

    req = _urlreq.Request(
        f"{datameshx_url}/api/v1/workspaces",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with _urlreq.urlopen(req, timeout=10) as resp:
            data = _json.loads(resp.read().decode())
    except _urlerr.HTTPError as e:
        raise click.ClickException(f"Failed to list workspaces: HTTP {e.code} {e.reason}")
    ws = next((w for w in data.get("workspaces", []) if w.get("name") == name), None)
    if not ws:
        raise click.ClickException(f"Workspace {name!r} not found.")
    return ws


@workspace_group.group("label")
def label_group():
    """Add, remove, or list labels on a workspace."""


@label_group.command("add")
@click.argument("name")
@click.argument("label")
@click.option("--stage", default=None, help="Stage to target. Overrides STEVE_STAGE.")
def label_add(name: str, label: str, stage):
    """Add a label to a workspace (owner only)."""
    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}]", fg="cyan", err=True)
    ws = _find_workspace_by_name(datameshx_url, token, name)
    _trpc_mutation(datameshx_url, token, "addWorkspaceLabel", {"id": ws["id"], "label": label})
    click.secho(f"✓ label {label!r} added to {name!r}", fg="green")


@label_group.command("rm")
@click.argument("name")
@click.argument("label")
@click.option("--stage", default=None, help="Stage to target. Overrides STEVE_STAGE.")
def label_rm(name: str, label: str, stage):
    """Remove a label from a workspace (owner only)."""
    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}]", fg="cyan", err=True)
    ws = _find_workspace_by_name(datameshx_url, token, name)
    _trpc_mutation(datameshx_url, token, "removeWorkspaceLabel", {"id": ws["id"], "label": label})
    click.secho(f"✓ label {label!r} removed from {name!r}", fg="green")


@label_group.command("ls")
@click.argument("name")
@click.option("--stage", default=None, help="Stage to target. Overrides STEVE_STAGE.")
def label_ls(name: str, stage):
    """List labels on a workspace."""
    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}]", fg="cyan", err=True)
    ws = _find_workspace_by_name(datameshx_url, token, name)
    labels = ws.get("labels", [])
    if labels:
        for lbl in labels:
            click.echo(lbl)
    else:
        click.echo("(no labels)")


@workspace_group.command("create")
@click.argument("name")
@click.option("--description", default="", help="Workspace description")
@click.option("--template", default=None, help="Template ID. Run 'steve workspace templates' to list available templates.")
@click.option("--git-url", "git_url", default=None, help="Git URL of the workspace template repository.")
@click.option("--subfolder", default=None, help="Subfolder within the git repository to use as the template root.")
@click.option("--branch", default=None, help="Git branch of the template (used with --git-url).")
@click.option("--stage", default=None, help="Stage to create in (e.g. dev, prod). Overrides STEVE_STAGE.")
@click.option("--skip-if-exists", is_flag=True, help="Exit 0 silently if a workspace with this name already exists.")
def workspace_create(name: str, description: str, template: str | None, git_url: str | None, subfolder: str | None, branch: str | None, stage, skip_if_exists: bool):
    """Create a new workspace and stream provisioning progress."""
    import urllib.request as _urlreq
    import urllib.error as _urlerr
    import urllib.parse as _urlparse
    import json as _json
    from steve_cli.auth import save_credentials

    stage_label, datameshx_url, token = _resolve_stage(stage)
    base_url = datameshx_url.removeprefix("https://datameshx.")
    click.secho(f"[{stage_label}]", fg="cyan", err=True)

    click.echo(f"Creating workspace {click.style(name, fg='cyan', bold=True)}...")

    if git_url:
        # Use dedicated git-URL procedure — no template picker needed
        procedure = "createWorkspaceFromGitStream"
        input_data: dict = {"name": name, "gitUrl": git_url}
        if subfolder:   input_data["subfolder"]   = subfolder
        if branch:      input_data["branch"]       = branch
        if description: input_data["description"]  = description
    else:
        procedure = "createWorkspaceStream"
        # Resolve template interactively if not provided
        template_id = template
        if not template_id:
            try:
                params = _urlparse.urlencode({"input": _json.dumps({"json": None})})
                req = _urlreq.Request(
                    f"{datameshx_url}/trpc/templates?{params}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                with _urlreq.urlopen(req, timeout=10) as resp:
                    body = _json.loads(resp.read().decode())
                templates = body.get("result", {}).get("data", {}).get("json", []) or []
                if not templates:
                    click.secho("No templates available. Use --template to specify one.", fg="red", err=True)
                    raise SystemExit(1)
                if len(templates) == 1:
                    template_id = templates[0]["id"]
                    click.echo(f"Using template: {templates[0].get('name', template_id)}")
                else:
                    import questionary as _q
                    template_id = _q.select(
                        "Select a template:",
                        choices=[{"name": t.get("name", t["id"]), "value": t["id"]} for t in templates],
                    ).ask()
                    if not template_id:
                        raise SystemExit(0)
            except (SystemExit, KeyboardInterrupt):
                raise
            except Exception as e:
                click.secho(f"Could not fetch templates: {e}", fg="yellow", err=True)
                click.secho("Use --template <id> to specify one manually.", fg="yellow", err=True)
                raise SystemExit(1)

        input_data = {"name": name, "templateId": template_id}
        if description:
            input_data["description"] = description

    params = _urlparse.urlencode({"input": _json.dumps({"json": input_data})})
    url = f"{datameshx_url}/trpc/{procedure}?{params}"

    req = _urlreq.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "text/event-stream"})
    try:
        resp = _urlreq.urlopen(req, timeout=600)
    except _urlerr.HTTPError as e:
        if skip_if_exists and e.code == 409:
            click.secho(f"Workspace '{name}' already exists, skipping.", fg="yellow")
            return
        click.secho(f"Failed to start provisioning: HTTP {e.code} {e.reason}", fg="red", err=True)
        raise SystemExit(1)
    except Exception as e:
        click.secho(f"Connection failed: {e}", fg="red", err=True)
        raise SystemExit(1)

    workspace_id = None
    workspace_name = name
    event_type = None

    with resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8").rstrip("\r\n")
            if not line:
                event_type = None
                continue
            if line.startswith("event: "):
                event_type = line[7:]
                continue
            if not line.startswith("data: ") or event_type is not None:
                event_type = None
                continue

            # Regular data chunk (no event: type = actual subscription yield value)
            event_type = None
            try:
                payload = _json.loads(line[6:])
                update = payload.get("json", payload) if isinstance(payload, dict) else {}
            except Exception:
                continue

            step = update.get("step", "")
            status = update.get("status", "")
            message = update.get("message", step)

            if status == "completed":
                click.secho(f"  ✓ {message}", fg="green")
            elif status == "failed":
                error_msg = update.get("error", message)
                if skip_if_exists and ("already" in error_msg.lower() or "exist" in error_msg.lower()):
                    click.secho(f"Workspace '{name}' already exists, skipping.", fg="yellow")
                    return
                click.secho(f"  ✗ {error_msg}", fg="red", err=True)
                click.secho("Workspace creation failed.", fg="red", err=True)
                raise SystemExit(1)
            elif status == "in_progress":
                click.echo(f"  · {message}")

            if update.get("workspace"):
                ws = update["workspace"]
                workspace_id = ws.get("id")
                workspace_name = ws.get("name", name)

    if not workspace_id:
        click.secho("No workspace ID received from provisioning stream.", fg="red", err=True)
        raise SystemExit(1)

    click.secho(f"\n✓ Workspace {workspace_name} ({workspace_id}) created.", fg="green")

    # Auto-create a workspace-scoped token so the user can start using the workspace immediately
    try:
        body = _json.dumps({
            "name": f"CLI - {workspace_name}",
            "scopes": [f"workspace:{workspace_id}"],
            "expiresInHours": 168,
        }).encode()
        req = _urlreq.Request(
            f"{datameshx_url}/api/v1/principals",
            data=body,
            method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with _urlreq.urlopen(req, timeout=10) as resp_p:
            principal = _json.loads(resp_p.read().decode())
        new_token = principal.get("token")
        s3_endpoint = principal.get("s3Endpoint")
        if new_token:
            expires_at = principal.get("expiresAt")
            save_credentials(workspace_id, new_token, base_url=base_url, workspace_name=workspace_name,
                             expires_at=expires_at, s3_endpoint=s3_endpoint)
            click.secho("✓ Credentials saved — run: steve status", fg="green")
        else:
            click.secho(f"Token not in response. Run: steve login --workspace {workspace_id} --token stp_...", fg="yellow")
    except Exception as e:
        click.secho(f"Could not auto-save credentials: {e}", fg="yellow", err=True)
        click.secho(f"Run: steve login --workspace {workspace_id} --token stp_...", fg="yellow", err=True)


@workspace_group.command("clone")
@click.argument("name", required=False, default=None, metavar="[NAME]")
@click.option("--stage", default=None, help="Stage to target (e.g. dev, prod). Overrides STEVE_STAGE.")
@click.option("--dir", "target_dir", default=None, help="Directory to clone into (default: repo name).")
@click.option("--dry-run", is_flag=True, help="Print commands without executing them.")
def workspace_clone(name: str | None, stage, target_dir: str | None, dry_run: bool):
    """Clone a workspace git repo and register the age key for SOPS locally.

    You are added as a git collaborator automatically — no SSH key setup needed.
    This command fetches the workspace age private key and appends it to
    ~/.config/sops/age/keys.txt so that `steve setup env` / sops can decrypt secrets.

    NAME can be a workspace name or UUID. If omitted, an interactive selection list is shown.
    """
    import datetime as _dt
    import json as _json
    import pathlib as _pathlib
    import subprocess as _subprocess
    import urllib.parse as _urlparse
    import urllib.request as _urlreq

    stage_label, datameshx_url, token = _resolve_stage(stage)
    click.secho(f"[{stage_label}]", fg="cyan", err=True)

    # --- 1. Fetch workspace list ---
    try:
        req = _urlreq.Request(
            f"{datameshx_url}/api/v1/workspaces",
            headers={"Authorization": f"Bearer {token}"},
        )
        with _urlreq.urlopen(req, timeout=10) as resp:
            data = _json.loads(resp.read().decode())
    except Exception as e:
        raise click.ClickException(f"Could not fetch workspaces: {e}")

    workspaces = data.get("workspaces", [])
    if not workspaces:
        raise click.ClickException("No workspaces found.")

    # --- 2. Select workspace ---
    ws = None
    if name:
        matches = [w for w in workspaces if w.get("id") == name or w.get("name") == name]
        if not matches:
            raise click.ClickException(f"Workspace '{name}' not found.")
        ws = matches[0]
    else:
        import questionary as _q
        choice = _q.select(
            "Select a workspace to clone:",
            choices=[{"name": f"{w['name']} ({w['id'][:8]}…)", "value": w} for w in workspaces],
        ).ask()
        if not choice:
            raise SystemExit(0)
        ws = choice

    ws_id   = ws["id"]
    ws_name = ws["name"]

    # --- 3. Extract git URL ---
    git_resource = next((r for r in ws.get("resources", []) if r.get("type") == "git"), None)
    if not git_resource:
        raise click.ClickException(f"Workspace '{ws_name}' has no git repository.")
    git_url   = git_resource["url"]
    clone_dir = target_dir or git_url.rstrip("/").split("/")[-1].replace(".git", "")

    # --- 4. Fetch age key via getWorkspaceSecrets tRPC ---
    age_public_key = age_private_key = None
    try:
        params = _urlparse.urlencode({"input": _json.dumps({"json": {"id": ws_id}})})
        req = _urlreq.Request(
            f"{datameshx_url}/trpc/getWorkspaceSecrets?{params}",
            headers={"Authorization": f"Bearer {token}"},
        )
        with _urlreq.urlopen(req, timeout=10) as resp:
            secrets = _json.loads(resp.read().decode())
        age = secrets.get("result", {}).get("data", {}).get("json", {}).get("age", {})
        age_public_key  = age.get("publicKey")
        age_private_key = age.get("privateKey")
    except Exception as e:
        click.secho(f"⚠  Could not fetch age key: {e}", fg="yellow", err=True)

    age_keys_path = _pathlib.Path.home() / ".config" / "sops" / "age" / "keys.txt"
    age_key_exists = (
        bool(age_public_key)
        and age_keys_path.exists()
        and age_public_key in age_keys_path.read_text()
    )

    def _header(title: str):
        click.secho(f"\n── {title}", fg="cyan", bold=True)

    def _cmd(text: str):
        click.secho(text, fg="bright_black")

    def _ok(msg: str):
        click.secho(f"  ✓ {msg}", fg="green")

    def _skip(msg: str):
        click.secho(f"  · {msg} (already set up, skipping)", fg="yellow")

    # Step A: Age key
    if age_public_key and age_private_key:
        _header("Age key (SOPS)")
        timestamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        age_entry = (
            f"# created: {timestamp} stage: {stage_label} workspace: {ws_name}\n"
            f"# public key: {age_public_key}\n"
            f"{age_private_key}\n"
        )
        if dry_run:
            _cmd("mkdir -p ~/.config/sops/age")
            _cmd(f"cat >> ~/.config/sops/age/keys.txt << 'EOF'\n{age_entry.strip()}\nEOF")
        else:
            if age_key_exists:
                _skip("Age key already in ~/.config/sops/age/keys.txt")
            else:
                age_keys_path.parent.mkdir(parents=True, exist_ok=True)
                with open(age_keys_path, "a") as f:
                    f.write(age_entry)
                _ok(f"Age key appended to {age_keys_path}")
    else:
        click.secho("  ⚠  Age key not available for this workspace.", fg="yellow")

    # Step B: Git clone
    _header("Git clone")
    # Inject token into URL for HTTPS auth (oauth2:TOKEN@ prefix works with Gitea and GitHub)
    clone_url = git_url
    if token and git_url.startswith("https://"):
        import urllib.parse as _up
        _p = _up.urlparse(git_url)
        _netloc = f"oauth2:{token}@{_p.hostname}" + (f":{_p.port}" if _p.port else "")
        clone_url = _up.urlunparse(_p._replace(netloc=_netloc))
    clone_cmd = ["git", "clone", clone_url]
    if target_dir:
        clone_cmd.append(target_dir)
    # Print without token
    clone_cmd_str = " ".join(["git", "clone", git_url] + ([target_dir] if target_dir else []))
    if dry_run:
        _cmd(clone_cmd_str)
    else:
        click.echo(f"  $ {clone_cmd_str}")
        result = _subprocess.run(clone_cmd, capture_output=True)
        if result.returncode != 0:
            raise click.ClickException(f"git clone failed.\n{result.stderr.decode().strip()}")
        _ok(f"Cloned into {clone_dir}/")

    if dry_run:
        click.secho("\n(dry run — no changes made)", fg="yellow")
    else:
        click.secho(f"\n✓ Done. cd {clone_dir}", fg="green", bold=True)


@workspace_group.command("link")
@click.argument("consumer")
@click.argument("provider")
@click.option("--stage", default=None, help="Stage to target. Overrides STEVE_STAGE.")
@click.option("--message", default=None, help="Optional message sent with a consumer request.")
def workspace_link(consumer: str, provider: str, stage, message):
    """Link CONSUMER as a consumer of PROVIDER.

    If you own the provider workspace, the link is created immediately.
    If you own the consumer workspace, a request is sent to the provider owner for approval.
    """
    _, datameshx_url, token = _resolve_stage(stage)
    consumer_id = _resolve_workspace_id(datameshx_url, token, consumer)
    provider_id = _resolve_workspace_id(datameshx_url, token, provider)

    # Path 1: caller owns the producer — create link directly
    try:
        _trpc_mutation(datameshx_url, token, "addWorkspaceConsumer",
                       {"producerWorkspaceId": provider_id, "consumerWorkspaceId": consumer_id})
        click.secho(f"✓ '{consumer}' is now a consumer of '{provider}'.", fg="green")
        return
    except click.ClickException as e:
        if "HTTP 403" not in e.format_message() and "HTTP 401" not in e.format_message():
            raise

    # Path 2: caller owns the consumer — send a request to the provider owner
    click.echo(f"You are not the owner of '{provider}' — sending a consumer request instead.")
    try:
        payload = {"producerWorkspaceId": provider_id, "consumerWorkspaceId": consumer_id}
        if message:
            payload["message"] = message
        _trpc_mutation(datameshx_url, token, "requestWorkspaceConsumer", payload)
        click.secho(f"✓ Request sent. The owner of '{provider}' must approve it in the platform UI.", fg="yellow")
        return
    except click.ClickException as e2:
        if "HTTP 403" not in e2.format_message() and "HTTP 401" not in e2.format_message():
            raise

    # Neither side owned by the caller
    raise click.ClickException(
        f"You must own either '{consumer}' or '{provider}' to link them.\n"
        f"  Have the workspace owner use the platform UI or run this command."
    )


@main.group("config")
def config_group():
    """Manage steve CLI configuration (stages, defaults, etc.)."""


@config_group.command("set")
@click.argument("section")
@click.argument("key")
@click.argument("value")
def config_set(section: str, key: str, value: str):
    """Set a config value.

    Example: steve config set stage staging jds-staging.example.com
    """
    from steve_cli.config import set_value as _set_value
    _set_value(section, key, value)
    click.secho(f"[{section}] {key} = {value}", fg="green")


@config_group.command("get")
@click.argument("section")
@click.argument("key")
def config_get(section: str, key: str):
    """Get a single config value."""
    from steve_cli.config import get_value as _get_value
    val = _get_value(section, key)
    if val is None:
        click.secho(f"Not set: [{section}] {key}", fg="yellow", err=True)
        raise SystemExit(1)
    click.echo(val)


@config_group.command("rm")
@click.argument("section")
@click.argument("key")
def config_rm(section: str, key: str):
    """Remove a user-defined config value (built-in values cannot be removed)."""
    from steve_cli.config import remove_value as _remove_value
    try:
        _remove_value(section, key)
        click.secho(f"Removed [{section}] {key}", fg="green")
    except ValueError as e:
        click.secho(str(e), fg="red", err=True)
        raise SystemExit(1)
    except KeyError as e:
        click.secho(f"Not found: {e}", fg="yellow", err=True)
        raise SystemExit(1)


@config_group.command("ls")
@click.argument("section", required=False, default=None)
def config_ls(section: str | None):
    """List config values for a section, or all sections."""
    from steve_cli.config import get_section as _get_section, load_config as _load_config, BUILTIN_SECTIONS as _BUILTIN_SECTIONS

    if section:
        entries = _get_section(section)
        if not entries:
            click.echo(f"No values in [{section}]")
            return
        name_w = max(len(k) for k in entries) + 2
        val_w = max(len(v) for v, _ in entries.values()) + 2
        click.echo(f"{'NAME':<{name_w}}{'VALUE':<{val_w}}SOURCE")
        for k, (v, src) in sorted(entries.items()):
            src_label = click.style("built-in", fg="bright_black") if src == "built-in" else click.style("config", fg="cyan")
            click.echo(f"{k:<{name_w}}{v:<{val_w}}{src_label}")
    else:
        all_sections = set(_BUILTIN_SECTIONS) | set(_load_config().keys())
        for sec in sorted(all_sections):
            entries = _get_section(sec)
            click.secho(f"[{sec}]", fg="yellow", bold=True)
            for k, (v, src) in sorted(entries.items()):
                suffix = click.style("  (built-in)", fg="bright_black") if src == "built-in" else ""
                click.echo(f"  {k:<20}{v}{suffix}")


@main.group("charts")
def charts_group():
    """Manage Superset datasets and charts for this workspace."""


def _auto_detect_gold_producer(datameshx_url: str, dmx_token: str, ws_id: str) -> str | None:
    """Return the single producer workspace ID for ws_id, or None if the workspace has no producers."""
    import urllib.request as _urlreq
    import json as _json
    req = _urlreq.Request(
        f"{datameshx_url}/api/v1/workspaces/{ws_id}/with-producers",
        headers={"Authorization": f"Bearer {dmx_token}"},
    )
    with _urlreq.urlopen(req, timeout=10) as resp:
        data = _json.loads(resp.read().decode())
    producers = [w for w in data.get("workspaces", []) if w["id"] != ws_id]
    if len(producers) == 1:
        return producers[0]["id"]
    if len(producers) > 1:
        names = ", ".join(p.get("name", p["id"]) for p in producers)
        raise click.ClickException(
            f"Multiple producer workspaces found ({names}). Use --producer to specify one."
        )
    return None


@charts_group.command("sync")
@click.argument("table_name")
@click.option("--tier", default="bronze", type=click.Choice(["bronze", "silver", "gold"]), show_default=True)
@click.option("--schema", "schema_override", default=None, help="Trino schema (default: current git branch)")
@click.option("--producer", "producer_ws_name", default=None,
              help="Producer workspace name; use its gold database instead of this workspace's own. "
                   "Auto-detected for gold tier when this workspace is a consumer.")
def charts_sync(table_name: str, tier: str, schema_override: str | None, producer_ws_name: str | None):
    """Ensure a Superset dataset + table chart exist for TABLE_NAME.

    Creates the dataset if absent, then creates a table chart if none exists.
    Safe to re-run — both steps are idempotent.
    """
    _cwd = Path.cwd()
    for _ef in [".env", ".workspaces.env"]:
        load_dotenv(_cwd / _ef)
    from steve_cli.storage.branch import get_branch_prefix
    from steve_cli.superset.client import _make_superset_client

    schema = schema_override or get_branch_prefix()
    ss = _make_superset_client()

    producer_ws_id = None
    if producer_ws_name:
        _, datameshx_url, dmx_token = _resolve_stage(None)
        producer_ws_id = _resolve_workspace_id(datameshx_url, dmx_token, producer_ws_name)
    elif tier == "gold":
        try:
            _, datameshx_url, dmx_token = _resolve_stage(None)
            producer_ws_id = _auto_detect_gold_producer(datameshx_url, dmx_token, ss._ws_id)
        except click.ClickException:
            raise
        except Exception:
            pass  # fall through to own gold database

    ds = ss.ensure_dataset(tier, schema, table_name, producer_ws_id=producer_ws_id)
    ds_id = ds.get("id")
    if not ds_id:
        click.secho(f"✗ Dataset creation succeeded but returned no id — check Superset manually.", fg="yellow", err=True)
        raise SystemExit(1)
    chart = ss.ensure_chart(ds_id, table_name)
    click.secho(
        f"✓ Dataset: {schema}.{table_name} (id={ds_id})  "
        f"Chart: {chart.get('slice_name', table_name + ' (table)')} (id={chart.get('id')})",
        fg="green",
    )


@charts_group.command("list")
@click.option("--tier", default="bronze", type=click.Choice(["bronze", "silver", "gold"]), show_default=True)
def charts_list(tier: str):
    """List Superset datasets registered for this workspace tier."""
    _cwd = Path.cwd()
    for _ef in [".env", ".workspaces.env"]:
        load_dotenv(_cwd / _ef)
    from steve_cli.superset.client import _make_superset_client

    ss = _make_superset_client()
    datasets = ss.list_datasets(tier)
    if not datasets:
        click.echo("No datasets found.")
        return
    for ds in datasets:
        click.echo(f"  {ds.get('schema', '')}.{ds.get('table_name', '')}  (id={ds.get('id')})")



_register_aliases()

if __name__ == '__main__':
    main()
