"""
esquema_monitoreo.py
Objetivo: COM-108b: el padrón diario pasa a registrar el COMEDOR de cada atención
(columna nullable padron_diario.comedor_id), con backfill idempotente desde la
inferencia histórica comensales -> usuario_comedor, y seeds de los parámetros
de horario del monitoreo ejecutivo (apertura y hora de corte de alerta).
Regla de negocio:
  * comedor_id NOT NULL: atención atribuida (POS nuevo o carga masiva con comedor).
  * comedor_id NULL: fila legacy; el monitoreo la infiere SOLO si el comensal tiene
    una membresía activa inequívoca (un único comedor). Las filas de carga masiva
    sin comensal vinculado quedan NULL hasta re-cargar el histórico con comedor_id
    (la carga masiva COM-63 v2 es idempotente por fecha+comedor, ver routers/padron).
Idempotencia: ADD COLUMN IF NOT EXISTS / CREATE INDEX IF NOT EXISTS /
UPDATE condicional (WHERE comedor_id IS NULL) / ON CONFLICT DO NOTHING.
Uso: Importado por esquema_ubicaciones.aplicar_esquema_ubicaciones (paso 9 del
bootstrap, cuando ya existen comedores, usuario_comedor y padron_diario).
También ejecutable manualmente: python esquema_monitoreo.py
Referencia: ticket COM-108b (trazabilidad).
"""

import os
import psycopg2
import psycopg2.extras

DB_URL = os.getenv(
    "DATABASE_URL", "postgresql://nutri_admin:Nutri2026Secure!@db:5432/nutricomedor"
)

# =========================================================================
# DDL: columna de comedor en el padrón + índice de consulta del monitoreo
# =========================================================================
DDL_PADRON_COMEDOR = """
ALTER TABLE padron_diario
    ADD COLUMN IF NOT EXISTS comedor_id INT REFERENCES comedores(id);
CREATE INDEX IF NOT EXISTS idx_padron_diario_comedor_fecha
    ON padron_diario(comedor_id, fecha);
COMMENT ON COLUMN padron_diario.comedor_id IS
    'COM-108b: comedor de la atencion; NULL = legacy (se infiere por comensal si es inequivoco).';
"""

# =========================================================================
# Backfill idempotente: SOLO comensales con membresía activa inequívoca
# (un único comedor). La inferencia usa el mismo enlace que el sistema ya
# emplea en /padron/hoy y /padron/stats: comensales.id = usuario_comedor.usuario_id.
# =========================================================================
BACKFILL_PADRON_COMEDOR = """
UPDATE padron_diario pd
SET comedor_id = sub.comedor_id
FROM (
    SELECT c.id AS comensal_id, MIN(uc.comedor_id) AS comedor_id
    FROM comensales c
    JOIN usuario_comedor uc ON uc.usuario_id = c.id AND uc.estado_activo = TRUE
    GROUP BY c.id
    HAVING COUNT(DISTINCT uc.comedor_id) = 1
) sub
WHERE pd.comensal_id = sub.comensal_id
  AND pd.comedor_id IS NULL;
"""

# =========================================================================
# Seeds: horario operativo del comedor para el semáforo del monitoreo.
# El comedor piloto atiende de 11:30 a 13:30; la alerta de "sin registro"
# solo se dispara pasada la hora de corte (12:30 por defecto).
# =========================================================================
SEED_PARAMETROS_MONITOREO = """
INSERT INTO parametros_sistema (clave, valor, descripcion, categoria, tipo_dato) VALUES
('MONITOREO_HORA_APERTURA', '11:30',
 'Hora de apertura del comedor (HH:MM) para el monitoreo ejecutivo', 'MONITOREO', 'STRING'),
('MONITOREO_HORA_CORTE', '12:30',
 'Hora de corte: sin registro despues de esta hora se alerta posible no apertura', 'MONITOREO', 'STRING')
ON CONFLICT (clave) DO NOTHING;
"""


def aplicar(cur):
    """COM-108b: aplica DDL + backfill + seeds sobre un cursor abierto. Idempotente."""
    cur.execute(DDL_PADRON_COMEDOR)
    cur.execute(BACKFILL_PADRON_COMEDOR)
    cur.execute(SEED_PARAMETROS_MONITOREO)


def main():
    """Ejecución manual con resumen de verificación."""
    conn = psycopg2.connect(DB_URL)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        aplicar(cur)
        conn.commit()
        cur.execute("""
            SELECT COUNT(*) AS total,
                   COUNT(comedor_id) AS con_comedor
            FROM padron_diario;
        """)
        r = cur.fetchone()
        print(
            f"[COM-108b] padron_diario: {r['con_comedor']}/{r['total']} filas con comedor_id."
        )
        print(
            "[COM-108b] Las filas NULL restantes son cargas masivas sin comensal vinculado; "
            "re-cargue el historico con el campo comedor_id para atribuirlas."
        )
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
