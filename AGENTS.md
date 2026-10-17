# Instruções para agentes (Cursor / Claude / Grok)

Markdown livre, sem campos obrigatórios. Este arquivo segue a base do [.github da House](https://github.com/HOUSE-DE-CRIATIVIDADE/.github/blob/main/AGENTS.md). O `AGENTS.md` mais próximo do arquivo editado é o que vale.

O jeito de trabalhar está no [CONTRIBUTING.md](https://github.com/HOUSE-DE-CRIATIVIDADE/.github/blob/main/CONTRIBUTING.md). Vulnerabilidade e segredo estão no [SECURITY.md](https://github.com/HOUSE-DE-CRIATIVIDADE/.github/blob/main/SECURITY.md).

## Visão geral do projeto

O DropHouse descarrega as fotos do cartão SD, organiza por Servir, edita e envia ao Google Drive.

É pra equipe de fotografia do Ministério. Os projetos da House são:

- PreHouse é o Premiere da House.
- PhotoHouse é o Photoshop da House.
- LightHouse é o Lightroom da House.
- DropHouse é o descarregador de fotos da House.
- HOUSE-ROOM é o site central da House.
- House Academy é a plataforma de cursos da House.

A missão da House é creative minds for the kingdom.

## Comandos

Rode os testes antes de commitar e corrija até ficar verde.

- Setup e Dev: `./rodar.sh` (Linux/macOS) ou `rodar.bat` (Windows). Cria o `.venv` e abre em `http://localhost:50007`.
- Conversor RAW (uma vez): `python packaging/baixar_lightcraft.py`
- Teste: `.venv/bin/pip install pytest httpx` e `.venv/bin/python -m pytest tests -q`
- Lint: não há lint configurado.
- Build: `pip install pyinstaller` e `pyinstaller --noconfirm packaging/descarregador.spec` (sai em `dist/`).

## Estrutura do repositório

- `app/` — servidor FastAPI (`main.py`) e regras: cartão e cópia (`transfer.py`), editor (`editor.py`), RAW (`raw.py`), Drive (`drive.py`), rede local (`lan.py`), painel do celular (`painel.py`).
- `app/static/` — interface sem framework: `index.html`, `app.js`, `style.css` e `painel.html`.
- `packaging/` — PyInstaller, instaladores e testes do programa compilado.
- `tests/` — testes com pytest.

## Estilo de código

Python e JavaScript puro, sem build no front. Nomes, comentários e textos de interface ficam em português.

Siga o padrão do código ao redor.

## Impeccable

A skill Impeccable está instalada para trabalho de interface e design: `.claude/skills/impeccable` para o Claude Code e `.cursor/skills/impeccable` para o Cursor. Os agentes ficam em `.claude/agents` e `.cursor/agents`, o hook do Claude Code em `.claude/settings.local.json` e o do Cursor em `.cursor/hooks.json`.

Toda mudança visual passa pelo Impeccable. Comece por `/impeccable init` se o `PRODUCT.md` e o `DESIGN.md` ainda não existirem. Para tela existente use `/impeccable critique` ou `/impeccable audit`, e feche com `/impeccable polish`.

## Testes

Adicione ou atualize testes para o que mudar. Rode o comando de teste acima.

## Issues

O título da issue sempre leva a tag `[BUG]` ou `[IDEIA]`. O corpo tem Contexto, Escopo e Fora de escopo. Use os modelos de issue da organização.

## Labels

Use só as labels padrão da org: `bug`, `ideia`, `design`, `vídeo`, `copy`, `docs`, `urgente` e `ajuda`. Nunca crie labels `priority:*`. A prioridade fica no campo Priority do Project da org.

## Git

Trabalhe numa branch sua, com prefixo `feat/`, `fix/`, `design/`, `chore/` ou `docs/`. Nunca faça commit direto na `main`. O pull request aponta para a `main` e precisa de pelo menos 1 aprovação do líder. Nunca faça merge sem um OK explícito.

## Versão

Este projeto não tem `package.json`. A versão fica no `VERSION` e sai no push da `main`, pelas regras de `packaging/calcular_versao.py`. Não edite o `VERSION` na mão: use `python packaging/nova_versao.py <versão>` só quando o líder pedir.

## Commits

A mensagem é curta e leva um prefixo: `FEAT:`, `FIX:`, `DOCS:` ou `CHORE:`.

## Pull request

O título leva um prefixo: `FEAT:`, `FIX:`, `DOCS:` ou `CHORE:`. Use o modelo de PR da organização. Descreva como testar. Se a mudança for visual, inclua print ou vídeo. Uma mudança por PR.

## Segurança

Nunca faça commit de segredo: `.env`, chave, token ou senha. Não logue dados pessoais. Dependência nova só entra com justificativa. Se algo vazar, avise os admins na hora.

## Limites do agente

Nunca faça merge, deploy, force-push, apagar branches ou mexer em configuração da org sem OK explícito do líder. Não edite arquivos gerados nem lockfiles na mão. Em dúvida, pergunte.
