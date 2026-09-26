"""
CLI hf-agreements — управление согласиями на обработку ПД в Huntflow.

Команды:
  list-agreements  — показать известные источники согласия (офлайн, из constants)
  set-agreement    — проставить согласие всем кандидатам вакансии
  logout           — удалить токен из Keychain
"""

from __future__ import annotations

import asyncio
import sys

import click
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .auth import _validate_or_exit, clear_token, get_token
from .api import HFClient, run_pipeline
from .constants import AGREEMENT_SOURCES, DEFAULT_SOURCE_SLUG, resolve_source

console = Console()


# ──────────────────────────────────────────────────────────────────────────────
# Группа
# ──────────────────────────────────────────────────────────────────────────────

@click.group(context_settings={"help_option_names": ["-h", "--help"]})
def cli() -> None:
    """🔐 hf-agreements — согласия на обработку ПД в Huntflow."""


# ──────────────────────────────────────────────────────────────────────────────
# list-agreements (офлайн)
# ──────────────────────────────────────────────────────────────────────────────

@cli.command("list-agreements")
def list_agreements() -> None:
    """📚 Показать известные источники согласия (константы в constants.py)."""
    t = Table(title="Источники согласия")
    t.add_column("Slug", style="cyan", no_wrap=True)
    t.add_column("ID (уходит в POST)", justify="right")
    t.add_column("Foreign (справочно)", overflow="fold")
    t.add_column("Название")
    for slug, s in AGREEMENT_SOURCES.items():
        marker = " [dim]← дефолт[/dim]" if slug == DEFAULT_SOURCE_SLUG else ""
        t.add_row(slug, str(s.id), s.foreign or "—", s.name + marker)
    console.print(t)
    console.print(
        "[dim]В POST уходит поле id (integer). Foreign — только для сверки "
        "с веб-интерфейсом Huntflow.[/dim]"
    )
    console.print(
        "[dim]Обновлять вручную в hf_agreements/constants.py при добавлении "
        "новой записи в Huntflow.[/dim]"
    )


# ──────────────────────────────────────────────────────────────────────────────
# set-agreement
# ──────────────────────────────────────────────────────────────────────────────

@cli.command("set-agreement")
@click.option(
    "-v", "--vacancy", "vacancy_id",
    type=int, required=True,
    help="ID вакансии",
)
@click.option(
    "-s", "--source", "source_value",
    type=str, default=None,
    help=f"Источник согласия: slug, id или foreign. "
         f"По умолчанию — '{DEFAULT_SOURCE_SLUG}'.",
)
@click.option(
    "--dry-run", is_flag=True, default=False,
    help="Показать список кандидатов без установки согласия",
)
@click.option(
    "-a", "--account", "account_id",
    type=int, default=None,
    help="ID аккаунта (по умолчанию — первый доступный)",
)
def set_agreement(
    vacancy_id: int,
    source_value: str | None,
    dry_run: bool,
    account_id: int | None,
) -> None:
    """📝 Проставить согласие на обработку ПД всем кандидатам вакансии.

    Собирает всех кандидатов, когда-либо связанных с вакансией, и для каждого
    вызывает POST /agreement_manual. Rate limit Huntflow: 1 запрос в час на
    кандидата — при повторном запуске для части кандидатов вернётся ошибка,
    она будет залогирована без остановки процесса.
    """
    # 1) Резолвим источник из констант
    slug_or_id = source_value or DEFAULT_SOURCE_SLUG
    try:
        source = resolve_source(slug_or_id)
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        sys.exit(1)

    # 2) Токен и клиент
    token = get_token()
    _validate_or_exit(token)
    client = HFClient(token)

    try:
        acc = account_id or client.current_account_id()
    except Exception as e:
        console.print(Panel(f"[red]{e}[/red]", title="Не удалось определить аккаунт"))
        sys.exit(1)

    console.print(Panel(
        f"[bold]account_id:[/bold]    {acc}\n"
        f"[bold]vacancy_id:[/bold]    {vacancy_id}\n"
        f"[bold]source:[/bold]        {source.name}\n"
        f"[bold]source.id:[/bold]     {source.id}\n"
        f"[bold]dry_run:[/bold]       {'да' if dry_run else 'нет'}",
        title="Параметры запуска",
        border_style="blue",
    ))

    # 3) Пайплайн
    try:
        applicants, result = asyncio.run(run_pipeline(
            token=token,
            account_id=acc,
            vacancy_id=vacancy_id,
            source_id=source.id,
            dry_run=dry_run,
            console=console,
        ))
    except Exception as e:
        console.print(Panel(f"[red]{e}[/red]", title="Пайплайн упал"))
        sys.exit(1)

    # 4) dry-run — только список
    if dry_run:
        t = Table(
            title=f"Кандидаты вакансии {vacancy_id} (dry-run, всего {len(applicants)})"
        )
        t.add_column("ID", justify="right")
        t.add_column("Имя", overflow="fold")
        for a in applicants:
            aid = a.get("id", "")
            name = f"{a.get('last_name') or ''} {a.get('first_name') or ''}".strip()
            t.add_row(str(aid), name or "—")
        console.print(t)
        console.print("[yellow]DRY-RUN: POST не выполнялся.[/yellow]")
        return

    # 5) Сводка
    ok_n = len(result.ok)
    rl_n = len(result.rate_limited)
    fail_n = len(result.failed)

    console.print(Panel(
        f"✅ Успешно:        [green]{ok_n}[/green]\n"
        f"⏳ Rate-limited:   [yellow]{rl_n}[/yellow]  "
        f"[dim](429 — согласие уже стоит или ставилось < часа назад)[/dim]\n"
        f"❌ Ошибок:         [red]{fail_n}[/red]\n"
        f"Всего кандидатов: {result.total}",
        title="Итог",
    ))

    if result.rate_limited:
        console.print(
            "[yellow]Rate-limited ID:[/yellow] "
            + ", ".join(str(i) for i in sorted(result.rate_limited))
        )

    if result.failed:
        t = Table(title="Кандидаты с ошибками")
        t.add_column("ID", justify="right")
        t.add_column("Причина", overflow="fold")
        for aid, err in result.failed:
            t.add_row(str(aid), err or "")
        console.print(t)


# ──────────────────────────────────────────────────────────────────────────────
# logout
# ──────────────────────────────────────────────────────────────────────────────

@cli.command("logout")
def logout() -> None:
    """🚪 Удалить сохранённый API-токен из Keychain."""
    clear_token()


if __name__ == "__main__":
    cli()