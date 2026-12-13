"""
THE CORNER POOL LEAGUE — BOT OFICIAL TEMPORADA 01

Instalación:
    py -m pip install -U discord.py

Variables de entorno necesarias en PowerShell:
    $env:DISCORD_BOT_TOKEN = Read-Host "Pega tu token nuevo" -AsSecureString
    $env:DISCORD_BOT_TOKEN = [System.Net.NetworkCredential]::new("", $env:DISCORD_BOT_TOKEN).Password
    $env:DISCORD_GUILD_ID = "ID_DE_TU_SERVIDOR"

Inicio:
    py .\bot_torneo.py

La base de datos torneo.db se crea automáticamente en esta misma carpeta.
No compartas tu token. Si ya fue expuesto, usa Reset Token en Discord Developer Portal.
"""

import os
import shutil
import sqlite3
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

TOKEN = os.getenv("DISCORD_BOT_TOKEN")
GUILD_ID = os.getenv("DISCORD_GUILD_ID")

if not TOKEN:
    raise RuntimeError("Falta DISCORD_BOT_TOKEN. Configura el token en PowerShell.")
if not GUILD_ID:
    raise RuntimeError("Falta DISCORD_GUILD_ID. Configura el ID del servidor en PowerShell.")

GUILD_ID = int(GUILD_ID)
# Railway: monta un volumen en /data para conservar la base de datos.
# En ejecución local, la base de datos permanece junto al archivo del bot.
VOLUME_PATH = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", ".")
os.makedirs(VOLUME_PATH, exist_ok=True)
DB_PATH = os.getenv("DB_PATH", os.path.join(VOLUME_PATH, "torneo.db"))

# Primera ejecución en Railway: copia la base incluida al volumen si está vacío.
# En los siguientes reinicios, conserva la base que ya está en el volumen.
SEED_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "torneo.db")
if not os.path.exists(DB_PATH) and os.path.isfile(SEED_DB_PATH):
    if os.path.abspath(SEED_DB_PATH) != os.path.abspath(DB_PATH):
        shutil.copy2(SEED_DB_PATH, DB_PATH)


# ----------------------------- BASE DE DATOS -----------------------------

db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row
db.execute("PRAGMA foreign_keys = ON")


def columns(table: str):
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def add_column_if_missing(table: str, name: str, definition: str):
    if name not in columns(table):
        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def init_db():
    # Conserva las tablas de la primera versión si ya existen.
    db.execute("""
        CREATE TABLE IF NOT EXISTS jugadores (
            discord_id INTEGER PRIMARY KEY,
            nombre TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS resultados (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            jugador1 INTEGER NOT NULL,
            jugador2 INTEGER NOT NULL,
            marcador1 INTEGER NOT NULL,
            marcador2 INTEGER NOT NULL
        )
    """)

    add_column_if_missing("jugadores", "activo", "INTEGER NOT NULL DEFAULT 1")
    add_column_if_missing("resultados", "fecha", "INTEGER NOT NULL DEFAULT 1")
    add_column_if_missing("resultados", "tipo", "TEXT NOT NULL DEFAULT 'regular'")
    add_column_if_missing("resultados", "ronda", "TEXT")
    add_column_if_missing("resultados", "administrativo", "INTEGER NOT NULL DEFAULT 0")

    db.execute("""
        CREATE TABLE IF NOT EXISTS calendario (
            fecha INTEGER NOT NULL,
            jugador1 INTEGER NOT NULL,
            jugador2 INTEGER NOT NULL,
            PRIMARY KEY (fecha, jugador1, jugador2)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS detalle_partidas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            resultado_id INTEGER NOT NULL,
            numero_partida INTEGER NOT NULL,
            ganador_id INTEGER NOT NULL,
            j1_ba INTEGER NOT NULL,
            j1_br INTEGER NOT NULL,
            j2_ba INTEGER NOT NULL,
            j2_br INTEGER NOT NULL,
            vi INTEGER NOT NULL DEFAULT 0,
            UNIQUE(resultado_id, numero_partida),
            FOREIGN KEY(resultado_id) REFERENCES resultados(id) ON DELETE CASCADE
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS resultados_copas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            copa TEXT NOT NULL,
            ronda TEXT NOT NULL,
            jugador1 INTEGER NOT NULL,
            jugador2 INTEGER NOT NULL,
            marcador1 INTEGER NOT NULL,
            marcador2 INTEGER NOT NULL,
            UNIQUE(copa, ronda, jugador1, jugador2)
        )
    """)
    db.commit()


init_db()

# ------------------------------- BOT -------------------------------------

intents = discord.Intents.default()
intents.guilds = True
class PoolLeagueBot(commands.Bot):
    async def setup_hook(self):
        guild = discord.Object(id=GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        print(f"Comandos sincronizados: {len(synced)}")


bot = PoolLeagueBot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    print(f"Bot conectado como {bot.user}")
    print("THE CORNER POOL LEAGUE está listo.")


# -------------------------- AYUDANTES / PERMISOS -------------------------

def is_staff(interaction: discord.Interaction) -> bool:
    roles = getattr(interaction.user, "roles", [])
    names = {r.name.casefold() for r in roles}
    return "organización" in names or "arbitro" in names or "árbitro" in names


async def staff_only(interaction: discord.Interaction) -> bool:
    if not is_staff(interaction):
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Este comando es exclusivo de Organización y Árbitros.",
                ephemeral=True
            )
        return False
    return True


def player_row(discord_id: int):
    return db.execute(
        "SELECT * FROM jugadores WHERE discord_id = ?", (discord_id,)
    ).fetchone()


def player_name(discord_id: int) -> str:
    row = player_row(discord_id)
    return row["nombre"] if row else f"ID {discord_id}"


def registered_ids(active_only=False):
    sql = "SELECT discord_id FROM jugadores"
    if active_only:
        sql += " WHERE activo = 1"
    sql += " ORDER BY nombre COLLATE NOCASE"
    return [r["discord_id"] for r in db.execute(sql).fetchall()]


def match_already_recorded(j1: int, j2: int, fecha: int):
    return db.execute("""
        SELECT id FROM resultados
        WHERE tipo = 'regular' AND fecha = ?
          AND ((jugador1 = ? AND jugador2 = ?)
            OR (jugador1 = ? AND jugador2 = ?))
    """, (fecha, j1, j2, j2, j1)).fetchone()


def scheduled_match(fecha: int, j1: int, j2: int):
    return db.execute("""
        SELECT 1 FROM calendario
        WHERE fecha = ?
          AND ((jugador1 = ? AND jugador2 = ?)
            OR (jugador1 = ? AND jugador2 = ?))
    """, (fecha, j1, j2, j2, j1)).fetchone()


def insert_regular_result(fecha: int, winner_or_j1: int, j2: int,
                          score1: int, score2: int, admin=False):
    db.execute("""
        INSERT INTO resultados
        (jugador1, jugador2, marcador1, marcador2, fecha, tipo, ronda, administrativo)
        VALUES (?, ?, ?, ?, ?, 'regular', NULL, ?)
    """, (winner_or_j1, j2, score1, score2, fecha, int(admin)))
    db.commit()


def build_standings():
    players = db.execute("""
        SELECT discord_id, nombre, activo FROM jugadores
    """).fetchall()

    stats = {}
    for p in players:
        stats[p["discord_id"]] = {
            "id": p["discord_id"], "nombre": p["nombre"], "activo": p["activo"],
            "pj": 0, "pg": 0, "pe": 0, "pp": 0, "pts": 0,
            "v20": 0, "gf": 0, "gc": 0, "directos": 0
        }

    rows = db.execute("""
        SELECT jugador1, jugador2, marcador1, marcador2
        FROM resultados WHERE tipo = 'regular'
    """).fetchall()

    for r in rows:
        j1, j2 = r["jugador1"], r["jugador2"]
        if j1 not in stats or j2 not in stats:
            continue
        a, b = stats[j1], stats[j2]
        m1, m2 = r["marcador1"], r["marcador2"]
        a["pj"] += 1
        b["pj"] += 1
        a["gf"] += m1
        a["gc"] += m2
        b["gf"] += m2
        b["gc"] += m1
        if m1 > m2:
            a["pg"] += 1
            a["pts"] += 3
            a["v20"] += int(m1 == 2 and m2 == 0)
            b["pp"] += 1
        elif m2 > m1:
            b["pg"] += 1
            b["pts"] += 3
            b["v20"] += int(m2 == 2 and m1 == 0)
            a["pp"] += 1
        else:
            a["pe"] += 1
            b["pe"] += 1
            a["pts"] += 1
            b["pts"] += 1

    # Desempate directo: puntos obtenidos solo entre jugadores empatados en puntos.
    groups = {}
    for s in stats.values():
        groups.setdefault(s["pts"], []).append(s["id"])

    for ids in groups.values():
        if len(ids) < 2:
            continue
        tied = set(ids)
        for r in rows:
            j1, j2 = r["jugador1"], r["jugador2"]
            if j1 not in tied or j2 not in tied:
                continue
            m1, m2 = r["marcador1"], r["marcador2"]
            if m1 > m2:
                stats[j1]["directos"] += 3
            elif m2 > m1:
                stats[j2]["directos"] += 3
            else:
                stats[j1]["directos"] += 1
                stats[j2]["directos"] += 1

    return sorted(
        stats.values(),
        key=lambda s: (
            s["pts"], s["directos"], s["gf"] - s["gc"], s["pg"], s["gf"]
        ),
        reverse=True
    )


def standings_text():
    standings = build_standings()
    if not standings:
        return "Todavía no hay jugadores inscritos."
    lines = [
        "**THE CORNER POOL LEAGUE — TABLA GENERAL**",
        "```",
        "POS  JUGADOR          PJ PG PE PP PTS V2-0",
        "-------------------------------------------"
    ]
    for pos, s in enumerate(standings, 1):
        name = s["nombre"][:15]
        lines.append(
            f"{pos:<4} {name:<15} {s['pj']:>2} {s['pg']:>2} "
            f"{s['pe']:>2} {s['pp']:>2} {s['pts']:>3} {s['v20']:>4}"
        )
    lines.append("```")
    lines.append("Desempates: enfrentamiento directo, diferencia de partidas y PG.")
    return "\n".join(lines)


def stats_text(discord_id: Optional[int] = None):
    rows = db.execute("""
        SELECT d.*, r.tipo
        FROM detalle_partidas d
        JOIN resultados r ON r.id = d.resultado_id
        WHERE r.tipo = 'regular'
    """).fetchall()

    ids = [discord_id] if discord_id else registered_ids()
    lines = ["**ESTADÍSTICAS INDIVIDUALES — FASE REGULAR**"]
    for pid in ids:
        p = player_row(pid)
        if not p:
            continue
        ba = br = vi = games = 0
        for r in rows:
            if r["j1_ba"] is None:
                continue
            if r["resultado_id"]:
                result = db.execute(
                    "SELECT jugador1, jugador2 FROM resultados WHERE id = ?",
                    (r["resultado_id"],)
                ).fetchone()
                if result["jugador1"] == pid:
                    ba += r["j1_ba"]; br += r["j1_br"]; games += 1
                elif result["jugador2"] == pid:
                    ba += r["j2_ba"]; br += r["j2_br"]; games += 1
                if r["ganador_id"] == pid and r["vi"]:
                    vi += 1
        lines.append(
            f"**{p['nombre']}** — BA: {ba} | BR: {br} | VI: {vi} "
            f"| Partidas con detalle: {games}"
        )
    if len(lines) == 1:
        return "No hay estadísticas registradas."
    lines.append("_BA: bolas embocadas · BR: bolas restantes · VI: vallas invictas._")
    lines.append("_Los detalles se ingresan por partida con /detalle_partida._")
    return "\n".join(lines)


async def post_to_channel(guild: discord.Guild, channel_name: str, content: str):
    channel = discord.utils.get(guild.text_channels, name=channel_name)
    if channel is None:
        return False
    await channel.send(content)
    return True


# ------------------------------- INSCRIPCIÓN -----------------------------

@bot.tree.command(name="inscribirme", description="Inscribirte en la liga")
@app_commands.guild_only()
async def inscribirme(interaction: discord.Interaction):
    if player_row(interaction.user.id):
        await interaction.response.send_message(
            "Ya estás registrado. Si tu inscripción está inactiva, habla con Organización.",
            ephemeral=True
        )
        return

    if len(registered_ids()) >= 10:
        await interaction.response.send_message(
            "Las inscripciones están completas: máximo 10 jugadores.",
            ephemeral=True
        )
        return

    role = discord.utils.get(interaction.guild.roles, name="Jugador")
    if role is None:
        await interaction.response.send_message(
            "No encuentro el rol Jugador. Avísale a Organización.",
            ephemeral=True
        )
        return

    try:
        await interaction.user.add_roles(role, reason="Inscripción a THE CORNER POOL LEAGUE")
    except discord.Forbidden:
        await interaction.response.send_message(
            "No puedo asignarte el rol. Revisa que mi rol esté por encima de Jugador "
            "y que tenga Gestionar roles.",
            ephemeral=True
        )
        return

    db.execute(
        "INSERT INTO jugadores (discord_id, nombre, activo) VALUES (?, ?, 1)",
        (interaction.user.id, interaction.user.display_name)
    )
    db.commit()
    await interaction.response.send_message(
        f"¡Inscripción completada, {interaction.user.mention}! 🎱 "
        f"Ya tienes el rol Jugador."
    )


@bot.tree.command(name="retirarme", description="Retirar mi inscripción antes de tener resultados")
@app_commands.guild_only()
async def retirarme(interaction: discord.Interaction):
    p = player_row(interaction.user.id)
    if not p or not p["activo"]:
        await interaction.response.send_message(
            "No tienes una inscripción activa.", ephemeral=True
        )
        return

    played = db.execute("""
        SELECT 1 FROM resultados
        WHERE tipo = 'regular' AND (jugador1 = ? OR jugador2 = ?)
        LIMIT 1
    """, (interaction.user.id, interaction.user.id)).fetchone()
    if played:
        await interaction.response.send_message(
            "Ya tienes resultados registrados. No puedo borrarte automáticamente; "
            "contacta a Organización para gestionar un abandono sin perder el historial.",
            ephemeral=True
        )
        return

    db.execute("DELETE FROM jugadores WHERE discord_id = ?", (interaction.user.id,))
    db.execute(
        "DELETE FROM calendario WHERE jugador1 = ? OR jugador2 = ?",
        (interaction.user.id, interaction.user.id)
    )
    db.commit()

    role = discord.utils.get(interaction.guild.roles, name="Jugador")
    if role and role in interaction.user.roles:
        try:
            await interaction.user.remove_roles(role, reason="Retiro de inscripción")
        except discord.Forbidden:
            await interaction.response.send_message(
                "Tu inscripción fue eliminada, pero no pude quitarte el rol Jugador. "
                "Organización puede retirarlo manualmente.",
                ephemeral=True
            )
            return

    await interaction.response.send_message(
        "Tu inscripción fue retirada y el cupo quedó disponible. 🎱",
        ephemeral=True
    )


@bot.tree.command(name="jugadores", description="Ver participantes inscritos")
@app_commands.guild_only()
async def jugadores(interaction: discord.Interaction):
    rows = db.execute("""
        SELECT nombre, activo FROM jugadores ORDER BY nombre COLLATE NOCASE
    """).fetchall()
    if not rows:
        await interaction.response.send_message("Todavía no hay participantes.")
        return
    lines = [
        f"{i}. {r['nombre']} {'— activo' if r['activo'] else '— retirado'}"
        for i, r in enumerate(rows, 1)
    ]
    await interaction.response.send_message(
        f"**Participantes: {sum(r['activo'] for r in rows)}/10 activos**\n" +
        "\n".join(lines)
    )


# ----------------------------- CALENDARIO --------------------------------

@bot.tree.command(name="crear_calendario", description="Crear las 9 fechas todos-contra-todos")
@app_commands.guild_only()
async def crear_calendario(interaction: discord.Interaction):
    if not await staff_only(interaction):
        return
    ids = registered_ids(active_only=True)
    if len(ids) != 10:
        await interaction.response.send_message(
            f"Se necesitan exactamente 10 jugadores activos. Actualmente hay {len(ids)}.",
            ephemeral=True
        )
        return
    if db.execute("SELECT 1 FROM calendario LIMIT 1").fetchone():
        await interaction.response.send_message(
            "Ya existe un calendario. Para evitar duplicados no lo volveré a crear. "
            "Si necesitas reiniciarlo, solicita ayuda a Organización.",
            ephemeral=True
        )
        return

    # Método del círculo: 10 jugadores, 9 fechas, 5 partidos por fecha.
    rotation = ids[:]
    for round_no in range(1, 10):
        for i in range(5):
            a, b = rotation[i], rotation[9 - i]
            db.execute(
                "INSERT INTO calendario (fecha, jugador1, jugador2) VALUES (?, ?, ?)",
                (round_no, a, b)
            )
        rotation = [rotation[0], rotation[-1]] + rotation[1:-1]
    db.commit()
    await interaction.response.send_message(
        "Calendario creado: 9 fechas, 5 enfrentamientos por fecha y 45 enfrentamientos totales. "
        "Usa `/calendario` para consultarlo y `/publicar_calendario` para publicarlo.",
        ephemeral=True
    )


@bot.tree.command(name="calendario", description="Consultar todas las fechas")
@app_commands.guild_only()
async def calendario(interaction: discord.Interaction):
    rows = db.execute("""
        SELECT fecha, jugador1, jugador2 FROM calendario
        ORDER BY fecha, jugador1
    """).fetchall()
    if not rows:
        await interaction.response.send_message(
            "Todavía no hay calendario. Organización debe usar /crear_calendario.",
            ephemeral=True
        )
        return
    lines = ["**CALENDARIO — FASE REGULAR**"]
    current = None
    for r in rows:
        if current != r["fecha"]:
            current = r["fecha"]
            lines.append(f"\n**Fecha {current}**")
        lines.append(f"• {player_name(r['jugador1'])} vs. {player_name(r['jugador2'])}")
    await interaction.response.send_message("\n".join(lines))


@bot.tree.command(name="publicar_calendario", description="Publicar el calendario en #calendario")
@app_commands.guild_only()
async def publicar_calendario(interaction: discord.Interaction):
    if not await staff_only(interaction):
        return
    rows = db.execute("""
        SELECT fecha, jugador1, jugador2 FROM calendario ORDER BY fecha, jugador1
    """).fetchall()
    if not rows:
        await interaction.response.send_message("Primero crea el calendario.", ephemeral=True)
        return
    chunks = ["**CALENDARIO OFICIAL — THE CORNER POOL LEAGUE**"]
    current = None
    for r in rows:
        if current != r["fecha"]:
            current = r["fecha"]
            chunks.append(f"\n**Fecha {current}**")
        chunks.append(f"• {player_name(r['jugador1'])} vs. {player_name(r['jugador2'])}")
    ok = await post_to_channel(interaction.guild, "calendario", "\n".join(chunks))
    await interaction.response.send_message(
        "Calendario publicado." if ok else "No encontré el canal #calendario.",
        ephemeral=True
    )


# ------------------------- RESULTADOS FASE REGULAR -----------------------

@bot.tree.command(name="resultado", description="Registrar resultado de una fecha regular")
@app_commands.guild_only()
@app_commands.describe(
    fecha="Número de fecha, de 1 a 9",
    jugador1="Primer jugador",
    jugador2="Segundo jugador",
    marcador1="Partidas ganadas por el jugador 1 (0, 1 o 2)",
    marcador2="Partidas ganadas por el jugador 2 (0, 1 o 2)"
)
async def resultado(
    interaction: discord.Interaction,
    fecha: app_commands.Range[int, 1, 9],
    jugador1: discord.Member,
    jugador2: discord.Member,
    marcador1: app_commands.Range[int, 0, 2],
    marcador2: app_commands.Range[int, 0, 2]
):
    if not await staff_only(interaction):
        return
    if jugador1.id == jugador2.id:
        await interaction.response.send_message("No pueden enfrentarse a sí mismos.", ephemeral=True)
        return
    if marcador1 + marcador2 != 2:
        await interaction.response.send_message(
            "En fase regular solo se aceptan 2-0, 1-1 o 0-2. No hay tercera partida.",
            ephemeral=True
        )
        return
    if not player_row(jugador1.id) or not player_row(jugador2.id):
        await interaction.response.send_message("Ambos deben estar inscritos.", ephemeral=True)
        return
    if not scheduled_match(fecha, jugador1.id, jugador2.id):
        await interaction.response.send_message(
            "Ese enfrentamiento no aparece en esa fecha del calendario.",
            ephemeral=True
        )
        return
    if match_already_recorded(jugador1.id, jugador2.id, fecha):
        await interaction.response.send_message(
            "Ya existe un resultado para ese enfrentamiento. Usa /borrar_resultado "
            "antes de volver a registrarlo.",
            ephemeral=True
        )
        return

    insert_regular_result(
        fecha, jugador1.id, jugador2.id, marcador1, marcador2, admin=False
    )
    await interaction.response.send_message(
        f"Resultado guardado — Fecha {fecha}\n"
        f"**{jugador1.display_name} {marcador1} - {marcador2} {jugador2.display_name}**\n"
        "La tabla se actualizará automáticamente al consultarla."
    )


@bot.tree.command(name="inasistencia", description="Dar victoria administrativa 2-0 por incomparecencia")
@app_commands.guild_only()
@app_commands.describe(
    fecha="Fecha del enfrentamiento",
    ganador="Jugador que recibe la victoria",
    ausente="Jugador que no se presentó"
)
async def inasistencia(
    interaction: discord.Interaction,
    fecha: app_commands.Range[int, 1, 9],
    ganador: discord.Member,
    ausente: discord.Member
):
    if not await staff_only(interaction):
        return
    if ganador.id == ausente.id:
        await interaction.response.send_message("Los jugadores deben ser distintos.", ephemeral=True)
        return
    if not scheduled_match(fecha, ganador.id, ausente.id):
        await interaction.response.send_message(
            "Ese enfrentamiento no aparece en esa fecha.", ephemeral=True
        )
        return
    if match_already_recorded(ganador.id, ausente.id, fecha):
        await interaction.response.send_message(
            "Ese enfrentamiento ya tiene resultado.", ephemeral=True
        )
        return
    insert_regular_result(fecha, ganador.id, ausente.id, 2, 0, admin=True)
    await interaction.response.send_message(
        f"Victoria administrativa registrada: **{ganador.display_name} 2-0 "
        f"{ausente.display_name}** (Fecha {fecha})."
    )


@bot.tree.command(name="borrar_resultado", description="Eliminar un resultado regular para corregirlo")
@app_commands.guild_only()
@app_commands.describe(
    fecha="Fecha del enfrentamiento",
    jugador1="Uno de los dos jugadores",
    jugador2="El otro jugador"
)
async def borrar_resultado(
    interaction: discord.Interaction,
    fecha: app_commands.Range[int, 1, 9],
    jugador1: discord.Member,
    jugador2: discord.Member
):
    if not await staff_only(interaction):
        return
    row = match_already_recorded(jugador1.id, jugador2.id, fecha)
    if not row:
        await interaction.response.send_message("No encontré ese resultado.", ephemeral=True)
        return
    db.execute("DELETE FROM detalle_partidas WHERE resultado_id = ?", (row["id"],))
    db.execute("DELETE FROM resultados WHERE id = ?", (row["id"],))
    db.commit()
    await interaction.response.send_message(
        "Resultado eliminado. Ahora puedes volver a registrarlo con /resultado."
    )


@bot.tree.command(name="abandono", description="Registrar abandono y adjudicar fechas pendientes")
@app_commands.guild_only()
@app_commands.describe(
    jugador="Jugador que abandona el torneo",
    ultima_fecha_jugada="Última fecha que alcanzó a disputar (0 si ninguna)"
)
async def abandono(
    interaction: discord.Interaction,
    jugador: discord.Member,
    ultima_fecha_jugada: app_commands.Range[int, 0, 9]
):
    if not await staff_only(interaction):
        return
    p = player_row(jugador.id)
    if not p:
        await interaction.response.send_message("Ese jugador no está inscrito.", ephemeral=True)
        return

    pending = db.execute("""
        SELECT fecha, jugador1, jugador2 FROM calendario
        WHERE fecha > ? AND (jugador1 = ? OR jugador2 = ?)
        ORDER BY fecha
    """, (ultima_fecha_jugada, jugador.id, jugador.id)).fetchall()

    awarded = 0
    for match in pending:
        j1, j2, fecha = match["jugador1"], match["jugador2"], match["fecha"]
        if match_already_recorded(j1, j2, fecha):
            continue
        rival = j2 if j1 == jugador.id else j1
        insert_regular_result(fecha, rival, jugador.id, 2, 0, admin=True)
        awarded += 1

    db.execute("UPDATE jugadores SET activo = 0 WHERE discord_id = ?", (jugador.id,))
    db.commit()

    role = discord.utils.get(interaction.guild.roles, name="Jugador")
    if role and role in jugador.roles:
        try:
            await jugador.remove_roles(role, reason="Abandono de la liga")
        except discord.Forbidden:
            pass

    await interaction.response.send_message(
        f"Abandono registrado para **{jugador.display_name}**. "
        f"Se adjudicaron {awarded} enfrentamientos pendientes por 2-0 a sus rivales. "
        "Los resultados ya disputados se conservaron."
    )


# ------------------------- TABLA Y ESTADÍSTICAS --------------------------

@bot.tree.command(name="tabla", description="Ver la clasificación automática")
@app_commands.guild_only()
async def tabla(interaction: discord.Interaction):
    await interaction.response.send_message(standings_text())


@bot.tree.command(name="publicar_tabla", description="Publicar la tabla en #tabla-general")
@app_commands.guild_only()
async def publicar_tabla(interaction: discord.Interaction):
    if not await staff_only(interaction):
        return
    ok = await post_to_channel(interaction.guild, "tabla-general", standings_text())
    await interaction.response.send_message(
        "Tabla publicada en #tabla-general." if ok else "No encontré #tabla-general.",
        ephemeral=True
    )


@bot.tree.command(name="estadisticas", description="Consultar BA, BR y VI de la fase regular")
@app_commands.guild_only()
@app_commands.describe(jugador="Opcional: consultar un jugador específico")
async def estadisticas(
    interaction: discord.Interaction,
    jugador: Optional[discord.Member] = None
):
    if jugador and not player_row(jugador.id):
        await interaction.response.send_message("Ese jugador no está inscrito.", ephemeral=True)
        return
    await interaction.response.send_message(
        stats_text(jugador.id if jugador else None)
    )


@bot.tree.command(name="publicar_estadisticas", description="Publicar estadísticas en #estadisticas")
@app_commands.guild_only()
async def publicar_estadisticas(interaction: discord.Interaction):
    if not await staff_only(interaction):
        return
    ok = await post_to_channel(interaction.guild, "estadisticas", stats_text())
    await interaction.response.send_message(
        "Estadísticas publicadas." if ok else "No encontré #estadisticas.",
        ephemeral=True
    )


@bot.tree.command(name="detalle_partida", description="Guardar BA y BR de ambos jugadores en una partida")
@app_commands.guild_only()
@app_commands.describe(
    resultado_id="ID que entrega /ver_resultados",
    numero_partida="Partida 1 o 2 de ese enfrentamiento",
    ganador="Ganador de esa partida",
    j1_ba="Bolas del grupo del jugador 1 embocadas",
    j1_br="Bolas del grupo del jugador 1 restantes",
    j2_ba="Bolas del grupo del jugador 2 embocadas",
    j2_br="Bolas del grupo del jugador 2 restantes"
)
async def detalle_partida(
    interaction: discord.Interaction,
    resultado_id: int,
    numero_partida: app_commands.Range[int, 1, 2],
    ganador: discord.Member,
    j1_ba: app_commands.Range[int, 0, 7],
    j1_br: app_commands.Range[int, 0, 7],
    j2_ba: app_commands.Range[int, 0, 7],
    j2_br: app_commands.Range[int, 0, 7]
):
    if not await staff_only(interaction):
        return
    r = db.execute(
        "SELECT * FROM resultados WHERE id = ? AND tipo = 'regular'",
        (resultado_id,)
    ).fetchone()
    if not r:
        await interaction.response.send_message(
            "No encontré ese resultado regular. Consulta /ver_resultados.",
            ephemeral=True
        )
        return
    if ganador.id not in (r["jugador1"], r["jugador2"]):
        await interaction.response.send_message(
            "El ganador debe ser uno de los dos participantes del resultado.",
            ephemeral=True
        )
        return
    if j1_ba + j1_br != 7 or j2_ba + j2_br != 7:
        await interaction.response.send_message(
            "Para cada jugador, BA + BR debe sumar 7 bolas. La negra no se cuenta.",
            ephemeral=True
        )
        return
    loser_ba = j2_ba if ganador.id == r["jugador1"] else j1_ba
    vi = int(loser_ba == 0)

    db.execute("""
        INSERT INTO detalle_partidas
        (resultado_id, numero_partida, ganador_id, j1_ba, j1_br, j2_ba, j2_br, vi)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(resultado_id, numero_partida) DO UPDATE SET
            ganador_id=excluded.ganador_id,
            j1_ba=excluded.j1_ba, j1_br=excluded.j1_br,
            j2_ba=excluded.j2_ba, j2_br=excluded.j2_br,
            vi=excluded.vi
    """, (
        resultado_id, numero_partida, ganador.id,
        j1_ba, j1_br, j2_ba, j2_br, vi
    ))
    db.commit()
    await interaction.response.send_message(
        f"Detalle guardado para el resultado #{resultado_id}, partida {numero_partida}. "
        f"VI para {ganador.display_name}: {'sí' if vi else 'no'}."
    )


@bot.tree.command(name="ver_resultados", description="Ver resultados regulares con sus ID")
@app_commands.guild_only()
async def ver_resultados(interaction: discord.Interaction):
    rows = db.execute("""
        SELECT id, fecha, jugador1, jugador2, marcador1, marcador2, administrativo
        FROM resultados WHERE tipo = 'regular' ORDER BY fecha, id
    """).fetchall()
    if not rows:
        await interaction.response.send_message("Todavía no hay resultados.")
        return
    lines = ["**RESULTADOS REGISTRADOS**"]
    for r in rows[:40]:
        extra = " (administrativo)" if r["administrativo"] else ""
        lines.append(
            f"#{r['id']} · Fecha {r['fecha']}: {player_name(r['jugador1'])} "
            f"{r['marcador1']}-{r['marcador2']} {player_name(r['jugador2'])}{extra}"
        )
    await interaction.response.send_message("\n".join(lines))


# -------------------------------- COPAS ----------------------------------

@bot.tree.command(name="copas", description="Generar los cruces de Oro y Plata al terminar la fase regular")
@app_commands.guild_only()
async def copas(interaction: discord.Interaction):
    if not await staff_only(interaction):
        return
    total = db.execute("""
        SELECT COUNT(*) FROM resultados WHERE tipo = 'regular'
    """).fetchone()[0]
    if total < 45:
        await interaction.response.send_message(
            f"La fase regular aún no está completa: hay {total}/45 resultados.",
            ephemeral=True
        )
        return

    ranking = build_standings()
    if len(ranking) != 10:
        await interaction.response.send_message(
            "Se necesitan los 10 participantes registrados para generar las copas.",
            ephemeral=True
        )
        return

    gold = ranking[:4]
    silver = ranking[4:]
    lines = [
        "**🏆 CLASIFICACIÓN A LAS COPAS**",
        "**COPA DE ORO — Semifinales**",
        f"• 1.º {gold[0]['nombre']} vs. 4.º {gold[3]['nombre']}",
        f"• 2.º {gold[1]['nombre']} vs. 3.º {gold[2]['nombre']}",
        "",
        "**COPA DE PLATA — Cuartos de final**",
        f"• 7.º {silver[2]['nombre']} vs. 10.º {silver[5]['nombre']}",
        f"• 8.º {silver[3]['nombre']} vs. 9.º {silver[4]['nombre']}",
        "",
        "**COPA DE PLATA — Semifinales**",
        f"• 5.º {silver[0]['nombre']} vs. ganador del cruce 8.º/9.º",
        f"• 6.º {silver[1]['nombre']} vs. ganador del cruce 7.º/10.º",
        "",
        "Todos los cruces de copa son al mejor de 3 partidas."
    ]
    await interaction.response.send_message("\n".join(lines))


@bot.tree.command(name="resultado_copa", description="Registrar un resultado de Copa de Oro o Plata")
@app_commands.guild_only()
@app_commands.choices(copa=[
    app_commands.Choice(name="Copa de Oro", value="oro"),
    app_commands.Choice(name="Copa de Plata", value="plata")
])
@app_commands.choices(ronda=[
    app_commands.Choice(name="Cuartos de final", value="Cuartos de final"),
    app_commands.Choice(name="Semifinal", value="Semifinal"),
    app_commands.Choice(name="Final", value="Final")
])
@app_commands.describe(
    jugador1="Primer jugador",
    jugador2="Segundo jugador",
    marcador1="Partidas ganadas por jugador 1",
    marcador2="Partidas ganadas por jugador 2"
)
async def resultado_copa(
    interaction: discord.Interaction,
    copa: app_commands.Choice[str],
    ronda: app_commands.Choice[str],
    jugador1: discord.Member,
    jugador2: discord.Member,
    marcador1: app_commands.Range[int, 0, 2],
    marcador2: app_commands.Range[int, 0, 2]
):
    if not await staff_only(interaction):
        return
    if jugador1.id == jugador2.id:
        await interaction.response.send_message("Los jugadores deben ser distintos.", ephemeral=True)
        return
    if max(marcador1, marcador2) != 2 or min(marcador1, marcador2) not in (0, 1):
        await interaction.response.send_message(
            "En copa el resultado debe ser 2-0, 2-1, 0-2 o 1-2 (mejor de 3).",
            ephemeral=True
        )
        return

    ranking = build_standings()
    if len(ranking) < 10:
        await interaction.response.send_message(
            "Primero deben estar inscritos los 10 jugadores y completada la fase regular.",
            ephemeral=True
        )
        return
    ids = [s["id"] for s in ranking]
    gold_ids = set(ids[:4])
    silver_ids = set(ids[4:])
    allowed = gold_ids if copa.value == "oro" else silver_ids
    if jugador1.id not in allowed or jugador2.id not in allowed:
        await interaction.response.send_message(
            "Uno o ambos jugadores no pertenecen a esta copa según la clasificación.",
            ephemeral=True
        )
        return
    if ronda.value == "Cuartos de final" and copa.value == "oro":
        await interaction.response.send_message(
            "La Copa de Oro comienza en semifinales.", ephemeral=True
        )
        return
    if db.execute("""
        SELECT 1 FROM resultados_copas
        WHERE copa=? AND ronda=? AND
        ((jugador1=? AND jugador2=?) OR (jugador1=? AND jugador2=?))
    """, (
        copa.value, ronda.value, jugador1.id, jugador2.id, jugador2.id, jugador1.id
    )).fetchone():
        await interaction.response.send_message(
            "Ese cruce ya tiene resultado registrado.", ephemeral=True
        )
        return

    db.execute("""
        INSERT INTO resultados_copas
        (copa, ronda, jugador1, jugador2, marcador1, marcador2)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        copa.value, ronda.value, jugador1.id, jugador2.id, marcador1, marcador2
    ))
    db.commit()
    await interaction.response.send_message(
        f"Resultado de Copa de {copa.value.title()} guardado — {ronda.value}:\n"
        f"**{jugador1.display_name} {marcador1}-{marcador2} {jugador2.display_name}**"
    )


@bot.tree.command(name="resultados_copa", description="Ver resultados de las copas")
@app_commands.guild_only()
async def resultados_copa(interaction: discord.Interaction):
    rows = db.execute("""
        SELECT * FROM resultados_copas ORDER BY copa, ronda, id
    """).fetchall()
    if not rows:
        await interaction.response.send_message("Todavía no hay resultados de copas.")
        return
    lines = ["**RESULTADOS DE COPAS**"]
    for r in rows:
        lines.append(
            f"• Copa {r['copa'].title()} — {r['ronda']}: "
            f"{player_name(r['jugador1'])} {r['marcador1']}-{r['marcador2']} "
            f"{player_name(r['jugador2'])}"
        )
    await interaction.response.send_message("\n".join(lines))


# ------------------------------- REGLAMENTO ------------------------------

@bot.tree.command(name="reglamento", description="Consultar las reglas principales de la liga")
@app_commands.guild_only()
async def reglamento(interaction: discord.Interaction):
    text = (
        "**THE CORNER POOL LEAGUE — TEMPORADA 01**\n\n"
        "**Fase regular:** 10 jugadores, 9 fechas, todos contra todos, 45 enfrentamientos. "
        "Cada cruce tiene máximo 2 partidas.\n"
        "**Puntuación:** victoria 2-0 = 3 puntos; empate 1-1 = 1 punto para cada uno; "
        "derrota 0-2 = 0 puntos.\n"
        "**Clasificación:** puestos 1.º al 4.º a Copa de Oro; puestos 5.º al 10.º a Copa de Plata.\n"
        "**Copas:** todos los cruces al mejor de 3 partidas.\n"
        "**Bola negra:** embocarla antes de limpiar el grupo, junto con la blanca, o sin que toque "
        "una banda antes de entrar implica perder la partida.\n"
        "**Plazos:** cada fecha tendrá entre 24 y 48 horas, según indique Organización.\n"
        "**Incomparecencia:** Organización puede adjudicar victoria administrativa 2-0.\n"
        "**Estadísticas:** PJ, PG, PE, PP, PTS, V2-0, BA, BR y VI. BA/BR se ingresan por partida.\n"
        "Organización tiene la última palabra ante situaciones no contempladas."
    )
    await interaction.response.send_message(text)


@bot.tree.command(name="publicar_reglamento", description="Publicar el resumen del reglamento en #reglamento")
@app_commands.guild_only()
async def publicar_reglamento(interaction: discord.Interaction):
    if not await staff_only(interaction):
        return
    text = (
        "**THE CORNER POOL LEAGUE — TEMPORADA 01**\n\n"
        "**Formato:** 10 jugadores, 9 fechas, todos contra todos, 45 enfrentamientos. "
        "Máximo 2 partidas por enfrentamiento.\n"
        "**Puntos:** 2-0 = 3 pts; 1-1 = 1 pt cada uno; 0-2 = 0 pts.\n"
        "**Copas:** 1.º-4.º Copa de Oro; 5.º-10.º Copa de Plata. Ambas al mejor de 3.\n"
        "**Bola negra:** antes de limpiar el grupo, junto con la blanca o sin tocar banda antes "
        "de entrar = derrota de la partida.\n"
        "**Plazos:** 24-48 horas por fecha, fijadas por Organización.\n"
        "**Incomparecencia:** victoria administrativa 2-0 para el rival.\n"
        "**Estadísticas:** PJ, PG, PE, PP, PTS, V2-0, BA, BR y VI.\n"
        "Organización tiene la última palabra ante situaciones no contempladas."
    )
    ok = await post_to_channel(interaction.guild, "reglamento", text)
    await interaction.response.send_message(
        "Reglamento publicado." if ok else "No encontré #reglamento.",
        ephemeral=True
    )


# ---------------------------- ERRORES Y ARRANQUE --------------------------

@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError
):
    message = "Ocurrió un error al ejecutar el comando. Revisa los datos e inténtalo nuevamente."
    if isinstance(error, app_commands.MissingPermissions):
        message = "No tienes permisos para ejecutar ese comando."
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)
    print(f"Error de comando: {error!r}")


bot.run(TOKEN)
