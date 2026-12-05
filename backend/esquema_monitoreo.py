"""
esquema_monitoreo.py
Objetivo: COM-108b: el padrón diario pasa a registrar el COMEDOR de cada atención
(columna nullable padron_diario.comedor_id), con backfill idempotente desde la
inferencia histórica comensales -> usuario_comedor, y seeds de los parámetros
de horario del monitoreo ejecutivo (apertura y hora de corte de alerta).
COM-108c (este archivo): siembra el MÓDULO de vista 'monitoreo_municipal' y lo
enlaza a los roles del Admin de Sistemas y a TODOS los roles que ya tienen el
módulo 'reportes' (misma audiencia: administrativo municipal y directiva). No se
adivinan nombres de roles municipales: la regla es data-driven y el backend de
monitoreo ya acota los datos por alcance (distrito / comedor propio).
Regla de negocio:
  * comedor_id NOT NULL: atención atribuida (POS nuevo o carga masiva con comedor).
  * comedor_id NULL: fila legacy; el monitoreo la infiere SOLO si el comensal tiene
    una membresía activa inequívoca (un único comedor). Las filas de carga masiva
    sin comensal vinculado quedan NULL hasta re-cargar el histórico con comedor_id
    (la carga masiva es idempotente por fecha+comedor, COM-108b).
Idempotencia: ADD COLUMN IF NOT EXISTS / CREATE INDEX IF NOT EXISTS /
UPDATE condicional / ON CONFLICT DO NOTHING. La siembra del módulo se ejecuta
solo si las tablas de vistas ya existen (guarda defensiva de orden de bootstrap);
si aún no existen, se aplica en el siguiente arranque sin error.
Uso: Importado por esquema_ubicaciones.aplicar_esquema_ubicaciones (paso 9 del
bootstrap). También ejecutable manualmente: python esquema_monitoreo.py
Referencia: tickets COM-108b / COM-108c (trazabilidad).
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
# Backfill idempotente: SOLO comensales con membresía activa inequívoca.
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
# =========================================================================
SEED_PARAMETROS_MONITOREO = """
INSERT INTO parametros_sistema (clave, valor, descripcion, categoria, tipo_dato) VALUES
('MONITOREO_HORA_APERTURA', '11:30',
 'Hora de apertura del comedor (HH:MM) para el monitoreo ejecutivo', 'MONITOREO', 'STRING'),
('MONITOREO_HORA_CORTE', '12:30',
 'Hora de corte: sin registro despues de esta hora se alerta posible no apertura', 'MONITOREO', 'STRING')
ON CONFLICT (clave) DO NOTHING;
"""

# =========================================================================
# COM-108c: módulo de vista del monitoreo + enlaces rol -> módulo.
# =========================================================================
SEED_MODULO_MONITOREO = """
INSERT INTO modulos_sistema (clave, nombre, descripcion) VALUES
('monitoreo_municipal', 'Monitoreo Municipal',
 'Monitoreo ejecutivo del dia por zonas y comedores: avance vs plan vigente, recaudacion y alertas con accion sugerida')
ON CONFLICT (clave) DO NOTHING;
"""

# Admin de Sistemas: explícito (rol garantizado por los seeds históricos).
SEED_MODULO_MONITOREO_ADMIN = """
INSERT INTO roles_modulos (rol_id, modulo_id)
SELECT r.id, m.id
FROM roles_grupo r
CROSS JOIN modulos_sistema m
WHERE r.nombre = 'Administrador de Sistemas'
  AND m.clave = 'monitoreo_municipal'
ON CONFLICT (rol_id, modulo_id) DO NOTHING;
"""

# Audiencia municipal/directiva: los mismos roles que ya tienen 'reportes'.
# Data-driven: no depende de nombres de roles municipales específicos.
SEED_MODULO_MONITOREO_AUDIENCIA = """
INSERT INTO roles_modulos (rol_id, modulo_id)
SELECT rm.rol_id, m.id
FROM roles_modulos rm
JOIN modulos_sistema mr ON mr.id = rm.modulo_id AND mr.clave = 'reportes'
CROSS JOIN modulos_sistema m
WHERE m.clave = 'monitoreo_municipal'
ON CONFLICT (rol_id, modulo_id) DO NOTHING;
"""


def _tablas_vistas_presentes(cur):
    """Guarda defensiva: la siembra del módulo requiere el esquema de vistas (COM-25)."""
    cur.execute("""
        SELECT COUNT(*) AS n
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_name IN ('modulos_sistema', 'roles_modulos', 'roles_grupo');
    """)
    return int(cur.fetchone()["n"]) == 3


def aplicar(cur):
    """COM-108b + COM-108c: DDL + backfill + parámetros + módulo. Idempotente."""
    cur.execute(DDL_PADRON_COMEDOR)
    cur.execute(BACKFILL_PADRON_COMEDOR)
    cur.execute(SEED_PARAMETROS_MONITOREO)
    # COM-108c: siembra del módulo solo si el esquema de vistas ya existe.
    if _tablas_vistas_presentes(cur):
        cur.execute(SEED_MODULO_MONITOREO)
        cur.execute(SEED_MODULO_MONITOREO_ADMIN)
        cur.execute(SEED_MODULO_MONITOREO_AUDIENCIA)
    else:
        print(
            "[COM-108c] Esquema de vistas aún no presente; el módulo se sembrará "
            "en el siguiente arranque (idempotente)."
        )


def main():
    """Ejecución manual con resumen de verificación."""
    conn = psycopg2.connect(DB_URL)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        aplicar(cur)
        conn.commit()
        cur.execute("""
            SELECT COUNT(*) AS total, COUNT(comedor_id) AS con_comedor
            FROM padron_diario;
        """)
        r = cur.fetchone()
        print(
            f"[COM-108b] padron_diario: {r['con_comedor']}/{r['total']} filas con comedor_id."
        )
        if _tablas_vistas_presentes(cur):
            cur.execute("""
                SELECT COUNT(*) AS n
                FROM roles_modulos rm
                JOIN modulos_sistema m ON m.id = rm.modulo_id
                WHERE m.clave = 'monitoreo_municipal';
            """)
            print(
                f"[COM-108c] Módulo 'monitoreo_municipal' enlazado a {cur.fetchone()['n']} roles."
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
