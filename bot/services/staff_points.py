"""Isolated staging ledger. The rule catalog is immutable within each version."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


POLICY = 1
PILOT_GUILD = 1472950966113276068
LEVELS = tuple(25 * n * (n - 1) for n in range(1, 11))
BRT = ZoneInfo("America/Sao_Paulo")
# Ordered labels form the exact selectable tiers. SYS and TL are not scoreable.
RULES = {
    "SUP": ("orientação que resolveu", "atendimento resolvido ou repasse aceito"),
    "MOD": ("orientação preventiva eficaz", "caso resolvido com revisão"),
    "OP": (None, "escalada resolvida ou apoio decisivo", "caso complexo ou recorrência corrigida"),
    "COD": (None, "repasse destravado", "processo corrigido e verificado"),
    "CHT": ("conversa iniciada com troca real", "conversa sustentada ou canal reativado"),
    "VCE": ("call aberta com participação confirmada", "atividade conduzida ou integração confirmada"),
    "EVT": (None, "evento realizado", "evento complexo realizado"),
    "DEV": ("correção validada", "entrega relevante validada", "mudança complexa testada"),
    "PJT": ("hipótese testada com conclusão útil", "prioridade decidida ou bloqueio resolvido", "produto novo entregue"),
    "ART": ("peça simples aprovada", "pacote aprovado", "ilustração maior aprovada"),
    "SND": ("efeito aprovado", "kit ou vinheta aprovada", "trilha ou identidade aprovada"),
    "MDG": ("ajuste testado em jogo", "spawn ou cenário jogável testado", "mundo ou minigame testado"),
    "UIX": ("ajuste aprovado", "tela ou fluxo validado", "revisão extensa validada"),
    "MKT": ("peça original publicada", "vídeo ou campanha publicada", "campanha complexa publicada"),
    "PTN": (None, "nova parceria recíproca confirmada", "ação conjunta maior confirmada"),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS staff_role (
  guild INTEGER NOT NULL, code TEXT NOT NULL, role INTEGER NOT NULL,
  PRIMARY KEY(guild,code), UNIQUE(guild,role)
);
CREATE TABLE IF NOT EXISTS staff_reviewer (
  guild INTEGER NOT NULL, member INTEGER NOT NULL, PRIMARY KEY(guild,member)
);
CREATE TABLE IF NOT EXISTS staff_event (
  id INTEGER PRIMARY KEY, guild INTEGER NOT NULL, member INTEGER NOT NULL,
  code TEXT NOT NULL, role INTEGER NOT NULL, policy INTEGER NOT NULL,
  evidence TEXT NOT NULL, detail TEXT NOT NULL, candidate INTEGER NOT NULL,
  suggested INTEGER NOT NULL, month TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE(guild,evidence), UNIQUE(guild,id)
);
CREATE TABLE IF NOT EXISTS staff_review (
  guild INTEGER NOT NULL, event INTEGER NOT NULL, reviewer INTEGER NOT NULL,
  points INTEGER NOT NULL CHECK(points BETWEEN 0 AND 40), reason TEXT NOT NULL,
  reviewed_at TEXT NOT NULL, PRIMARY KEY(guild,event),
  FOREIGN KEY(guild,event) REFERENCES staff_event(guild,id)
);
CREATE TABLE IF NOT EXISTS staff_ledger (
  guild INTEGER NOT NULL, event INTEGER NOT NULL, kind INTEGER NOT NULL CHECK(kind IN (1,-1)),
  delta INTEGER NOT NULL, actor INTEGER NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(guild,event,kind), FOREIGN KEY(guild,event) REFERENCES staff_review(guild,event),
  CHECK((kind=1 AND delta>0) OR (kind=-1 AND delta<0))
);
CREATE INDEX IF NOT EXISTS staff_event_rank ON staff_event(guild,code,month,member);
CREATE INDEX IF NOT EXISTS staff_event_history ON staff_event(guild,member,id);
CREATE TABLE IF NOT EXISTS staff_config_audit (
  id INTEGER PRIMARY KEY, guild INTEGER NOT NULL, actor INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('role','reviewer')), target TEXT NOT NULL,
  previous TEXT, current TEXT, created_at TEXT NOT NULL
);
"""


class StaffError(ValueError):
    """Safe message for the command caller."""


class StaffForbidden(StaffError):
    """Current authorization failed."""


class StaffConflict(StaffError):
    """An existing immutable record prevents the operation."""


class StaffNotFound(StaffError):
    """A record is absent in the authorized guild."""


def staff_store_path(levels_database_path):
    return Path(levels_database_path).with_name("staff_points_staging.sqlite3")


def normalized_code(code):
    code = code.strip().upper()
    if code not in RULES:
        raise StaffError("Escolha um cargo pontuável. SYS e TL não entram no rank.")
    return code


def normalize_evidence(value, guild):
    if not isinstance(value, str) or len(value) > 240 or any(c.isspace() for c in value):
        raise StaffError("Use um link de evidência válido, sem parâmetros.")
    try:
        url = urlsplit(value)
    except ValueError:
        raise StaffError("Link de evidência inválido.") from None
    if url.scheme == "https" and not url.query and not url.fragment:
        if url.netloc == "discord.com":
            pat = rf"/channels/{guild}/[0-9]{{15,20}}/[0-9]{{15,20}}/?"
            if re.fullmatch(pat, url.path):
                return "https://discord.com" + url.path.rstrip("/")
        if url.netloc == "github.com":
            hit = re.fullmatch(r"/msn-afterlife/(ayla|msnafterlife-site)/(pull|issues)/([1-9][0-9]{0,9})/?", url.path, re.I)
            if hit:
                repo, resource, number = hit.groups()
                return f"https://github.com/MSN-Afterlife/{repo.lower()}/{resource.lower()}/{number}"
    raise StaffError("Use uma mensagem deste servidor ou um PR/issue da Ayla ou do site.")


def score(code, tier, impact):
    rule = RULES[normalized_code(code)]
    if tier not in (1, 2, 3) or tier > len(rule) or rule[tier-1] is None:
        raise StaffError("Essa faixa não está prevista para este cargo.")
    if impact not in (0, 5, 10):
        raise StaffError("Impacto precisa ser 0, 5 ou 10.")
    return (5, 15, 30)[tier-1] + impact


def level_for(xp):
    return max(n for n, threshold in enumerate(LEVELS, 1) if max(xp, 0) >= threshold)


def now():
    return datetime.now(timezone.utc)


def bounded(value, size, error):
    value = value.strip()
    if not value or len(value) > size:
        raise StaffError(error)
    return value


class StaffStore:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connection(self, write=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Store private case links outside the economy databases.
        fd = None
        import os
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        finally:
            if fd is not None:
                os.close(fd)
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(SCHEMA)
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def set_role(self, guild, code, role, *, actor=None):
        code = normalized_code(code)
        try:
            with self.connection(True) as db:
                before = db.execute("SELECT role FROM staff_role WHERE guild=? AND code=?", (guild, code)).fetchone()
                if before and before["role"] != role and db.execute(
                    "SELECT 1 FROM staff_event WHERE guild=? AND code=? LIMIT 1", (guild, code),
                ).fetchone():
                    raise StaffConflict("Cargo tem histórico. Preserve o ID até existir migração auditável.")
                db.execute("INSERT INTO staff_role VALUES (?,?,?) ON CONFLICT(guild,code) DO UPDATE SET role=excluded.role", (guild, code, role))
                if actor is not None and (not before or before["role"] != role):
                    self._audit_config(db, guild, actor, "role", code, str(before["role"]) if before else None, str(role))
        except sqlite3.IntegrityError:
            raise StaffConflict("Este cargo Discord já está ligado a outro código.") from None

    @staticmethod
    def _audit_config(db, guild, actor, kind, target, previous, current):
        db.execute(
            "INSERT INTO staff_config_audit(guild,actor,kind,target,previous,current,created_at) VALUES (?,?,?,?,?,?,?)",
            (guild, actor, kind, target, previous, current, now().isoformat()),
        )

    def set_reviewer(self, guild, member, enabled, *, actor=None):
        with self.connection(True) as db:
            before = self._is_reviewer(db, guild, member)
            if enabled:
                db.execute("INSERT OR IGNORE INTO staff_reviewer VALUES (?,?)", (guild, member))
            else:
                db.execute("DELETE FROM staff_reviewer WHERE guild=? AND member=?", (guild, member))
            if actor is not None and before != enabled:
                self._audit_config(db, guild, actor, "reviewer", str(member), str(int(before)), str(int(enabled)))

    @staticmethod
    def _is_reviewer(db, guild, member):
        return db.execute("SELECT 1 FROM staff_reviewer WHERE guild=? AND member=?", (guild, member)).fetchone() is not None

    def _require_reviewer(self, db, guild, member):
        if not self._is_reviewer(db, guild, member):
            raise StaffForbidden("Seu usuário não está autorizado a revisar no piloto.")

    def configured_roles(self, guild):
        with self.connection() as db:
            return {r["code"]: r["role"] for r in db.execute("SELECT code,role FROM staff_role WHERE guild=?", (guild,))}

    def register(self, guild, member, role_ids, code, tier, evidence, detail):
        code = normalized_code(code)
        evidence = normalize_evidence(evidence, guild)
        detail = bounded(detail, 400, "Informe um resultado breve (até 400 caracteres).")
        suggestion = score(code, tier, 0)
        created = now()
        with self.connection(True) as db:
            row = db.execute("SELECT role FROM staff_role WHERE guild=? AND code=?", (guild, code)).fetchone()
            if not row or row["role"] not in role_ids or self._is_reviewer(db, guild, member):
                raise StaffForbidden("Cargo não configurado para você, ou sua função é somente de liderança.")
            old = db.execute("SELECT id,member,suggested FROM staff_event WHERE guild=? AND evidence=?", (guild, evidence)).fetchone()
            if old:
                if old["member"] == member:
                    return old["id"], False, old["suggested"]
                raise StaffConflict("A evidência já foi cadastrada neste servidor.")
            cur = db.execute(
                "INSERT INTO staff_event (guild,member,code,role,policy,evidence,detail,candidate,suggested,month,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (guild,member,code,row["role"],POLICY,evidence,detail,tier,suggestion,created.astimezone(BRT).strftime("%Y-%m"),created.isoformat()),
            )
            return cur.lastrowid, True, suggestion

    def pending(self, guild, reviewer):
        with self.connection() as db:
            self._require_reviewer(db, guild, reviewer)
            return db.execute(
                "SELECT e.id,e.code,e.suggested FROM staff_event e LEFT JOIN staff_review r "
                "ON r.guild=e.guild AND r.event=e.id WHERE e.guild=? AND r.event IS NULL ORDER BY e.id LIMIT 15", (guild,),
            ).fetchall()

    def event(self, guild, reviewer, event):
        with self.connection() as db:
            self._require_reviewer(db, guild, reviewer)
            row = db.execute("SELECT id,member,code,detail,evidence,candidate,suggested FROM staff_event WHERE guild=? AND id=?", (guild,event)).fetchone()
            if not row:
                raise StaffNotFound("Registro não encontrado neste servidor.")
            return row

    def review(self, guild, reviewer, event, tier, impact, reason, reject=False):
        reason = bounded(reason, 300, "Informe a justificativa em até 300 caracteres.")
        at = now().isoformat()
        with self.connection(True) as db:
            self._require_reviewer(db, guild, reviewer)
            row = db.execute("SELECT member,code,policy FROM staff_event WHERE guild=? AND id=?", (guild,event)).fetchone()
            if not row:
                raise StaffNotFound("Registro não encontrado neste servidor.")
            if row["member"] == reviewer:
                raise StaffForbidden("Não é permitido revisar a própria entrega.")
            if db.execute("SELECT 1 FROM staff_review WHERE guild=? AND event=?", (guild,event)).fetchone():
                raise StaffConflict("Esse registro já foi decidido.")
            if row["policy"] != POLICY:
                raise StaffConflict("Versão histórica indisponível; revisão suspensa.")
            points = 0 if reject else score(row["code"],tier,impact)
            db.execute("INSERT INTO staff_review VALUES (?,?,?,?,?,?)", (guild,event,reviewer,points,reason,at))
            if points:
                db.execute("INSERT INTO staff_ledger VALUES (?,?,1,?,?,?,?)", (guild,event,points,reviewer,reason,at))
            return points

    def reverse(self, guild, reviewer, event, reason):
        reason = bounded(reason, 300, "Informe a justificativa em até 300 caracteres.")
        with self.connection(True) as db:
            self._require_reviewer(db, guild, reviewer)
            row = db.execute(
                "SELECT e.member,l.delta FROM staff_event e JOIN staff_ledger l ON l.guild=e.guild AND l.event=e.id AND l.kind=1 "
                "WHERE e.guild=? AND e.id=? AND NOT EXISTS(SELECT 1 FROM staff_ledger x WHERE x.guild=e.guild AND x.event=e.id AND x.kind=-1)",
                (guild,event),
            ).fetchone()
            if not row:
                raise StaffConflict("Sem crédito elegível para estorno neste servidor.")
            if row["member"] == reviewer:
                raise StaffForbidden("Sem crédito elegível para estorno neste servidor.")
            db.execute("INSERT INTO staff_ledger VALUES (?,?, -1,?,?,?,?)", (guild,event,-row["delta"],reviewer,reason,now().isoformat()))
            return row["delta"]

    def rank(self, guild, code, month=None):
        code = normalized_code(code)
        where = " AND e.month=?" if month else ""
        params = (guild,code,month) if month else (guild,code)
        with self.connection() as db:
            rows = db.execute(
                "SELECT e.member,SUM(l.delta) AS xp FROM staff_event e JOIN staff_ledger l ON l.guild=e.guild AND l.event=e.id "
                "WHERE e.guild=? AND e.code=?" + where +
                " GROUP BY e.member HAVING SUM(l.delta)>0 ORDER BY xp DESC,e.member LIMIT 50", params,
            ).fetchall()
        return rows

    def balance(self, guild, member, code):
        code = normalized_code(code)
        with self.connection() as db:
            return db.execute(
                "SELECT COALESCE(SUM(l.delta),0) FROM staff_event e JOIN staff_ledger l ON l.guild=e.guild AND l.event=e.id "
                "WHERE e.guild=? AND e.member=? AND e.code=?", (guild,member,code),
            ).fetchone()[0]
