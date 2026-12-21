import pytest

from tests.policies.test_windows_shell_policies import _BLAST_ASK, _CD, _result, _shell_call


@pytest.mark.parametrize(
    ("command", "directory", "blast"),
    [
        ("$f = $(git ls-files '*.py'); rg -n foo -- $f", "ALLOW", "ALLOW"),
        ("rg -n x (Get-ChildItem -Name)", "ALLOW", "ALLOW"),
        ("rg -n 'x;y' -- $(Get-ChildItem -Name)", "ALLOW", "ALLOW"),
        ("rg foo -- $(git ls-files)", "ALLOW", "ALLOW"),
        ("git ls-files -- $(Get-ChildItem -Name)", "ALLOW", "ALLOW"),
        ("Get-Content file | Select-Object -First 2; rg -n x file", "ALLOW", "ALLOW"),
        ("Get-ChildItem -Name; rg --files | rg x", "ALLOW", "ALLOW"),
        ("git diff | rg x", "ALLOW", "ALLOW"),
        ("$files=rg --files; uv run pytest $files", "ALLOW", "ALLOW"),
        ("git fetch; echo $(git rev-parse HEAD)", "DENY", "ALLOW"),
        ("cd web", "DENY", "ALLOW"),
        ("Set-Location web", "DENY", "ALLOW"),
        ("git -C other status", "DENY", "ALLOW"),
        ("rg x -- $(git -C other ls-files)", "DENY", "ALLOW"),
        ("rg x -- $(Set-Content file text)", "DENY", "ALLOW"),
        ("rg x -- $(git ls-files | Out-File file)", "DENY", "ALLOW"),
        ("rg x -- $(git ls-files > file)", "DENY", "ALLOW"),
        ("rg x -- $(git ls-files) >> file", "DENY", "ALLOW"),
        ("rg x -- $(Remove-Item -Recurse dir)", "DENY", "ASK"),
        ("iex $(git ls-files)", "DENY", "ASK"),
        ("& $(git ls-files)", "DENY", "ASK"),
        ("$f = $(git ls-files); & $f", "DENY", "ASK"),
        ("rg x -- $(Invoke-WebRequest url)", "DENY", "ALLOW"),
        ("rg x -- $(git push)", "DENY", "ASK"),
        ("rg x -- $(rg x -- $(Set-Content file text))", "DENY", "ALLOW"),
        ("rg x -- $(git ls-files; `\nSet-Content file text)", "DENY", "ALLOW"),
        ("rg x -- $(git ls-files); Set-Content file text", "DENY", "ALLOW"),
        ("rg x -- $(git ls-files | ForEach-Object { $_ })", "DENY", "ALLOW"),
        ("rg x -- $(Start-Process app)", "DENY", "ASK"),
        ("rg x -- $(unknown)", "DENY", "ALLOW"),
        ("rg --pre app x -- $(git ls-files)", "DENY", "ALLOW"),
        ("rg x -- $(git ls-files ../other)", "DENY", "ALLOW"),
        ("rg x -- $(git ls-files --recurse-submodules)", "DENY", "ALLOW"),
        ("$env:PATH = $(git ls-files); rg x -- $env:PATH", "DENY", "ALLOW"),
    ],
)
def test_powershell_reads(command: str, directory: str, blast: str) -> None:
    event = _shell_call("sys_os_shell", command, powershell_host=True)
    assert (_result(_CD(event)), _result(_BLAST_ASK(event, {}))) == (directory, blast)
