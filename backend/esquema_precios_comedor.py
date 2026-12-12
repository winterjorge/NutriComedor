"""
esquema_precios_comedor.py
Objetivo: COM-106 Parte 1: migración idempotente que agrega a precios_venta la
          columna comedor_id (nullable) para que cada comedor pueda tener su propio
          precio de venta por tipo de comensal, conservando las filas existentes
          como PRECIO POR DEFECTO DEL DISTRITO (comedor_id NULL).
Regla de negocio (decisión del usuario, COM-106):
  * comedor_id NULL  -> precio global/distrital por defecto; lo hereda todo comedor
                        que no tenga precio propio.
  * comedor_id = X   -> precio propio del comedor X; tiene prioridad sobre el global.
  * Las filas previas a esta migración NO se modifican: quedan NULL y siguen siendo
    el precio vigente de todos los comedores, exactamente como antes (COM-59A).
Idempotencia: ADD COLUMN IF NOT EXISTS + índice IF NOT EXISTS + constraint agregado
  solo si no existe (bloque DO con pg_constraint). Ejecutable varias veces sin efecto
  acumulativo y sin tocar el CHECK de tipo_comensal que manipula
  esquema_carga_historica.py (COM-63), con el que coexiste sin conflicto.
Ejecución manual (Parte 1):
    docker compose exec api python esquema_precios_comedor.py
  El archivo también expone aplicar(cur) para que el runner de esquemas del proyecto
  lo invoque en despliegues futuros (se cablea en COM-106 Parte 2).
Historial:
  COM-106 Parte 1 (este archivo): creación. Sin cambios de datos, solo DDL aditivo.
Uso: Migración de esquema; no importa lógica de negocio.
Referencia: ticket COM-106 (trazabilidad).
"""
import os
import psycopg2
import psycopg2.extras

# COM-106: misma cadena de conexión que optimizador.py (patrón del proyecto).
DB_URL = os.getenv("DATABASE_URL", "postgresql://nutri_admin:Nutri2026Secure!@db:5432/nutricomedor")

# COM-106: sentencias DDL aditivas e idempotentes, en orden de aplicación.
DDL_PRECIOS_COMEDOR = [
    # 1) Columna nullable: NULL = precio global/distrital por defecto.
    """
    ALTER TABLE precios_venta
        ADD COLUMN IF NOT EXISTS comedor_id INTEGER;
    """,
    # 2) Llave foránea al comedor, solo si aún no existe (idempotente).
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conname = 'precios_venta_comedor_id_fkey'
        ) THEN
            ALTER TABLE precios_venta
                ADD CONSTRAINT precios_venta_comedor_id_fkey
                FOREIGN KEY (comedor_id) REFERENCES comedores(id)
                ON DELETE CASCADE;
        END IF;
    END $$;
    """,
    # 3) Índice para la consulta del vigente por (comedor, tipo).
    """
    CREATE INDEX IF NOT EXISTS idx_precios_venta_comedor_tipo
        ON precios_venta (comedor_id, tipo_comensal, vigente_desde DESC);
    """,
    # 4) Comentario de columna para auditoría y para el jurado/DBA.
    """
    COMMENT ON COLUMN precios_venta.comedor_id IS
        'COM-106: NULL = precio por defecto del distrito (global); valor = precio propio del comedor.';
    """,
]


def aplicar(cur):
    """
    COM-106: aplica la migración sobre un cursor abierto. Idempotente.
    No modifica filas existentes: el precio global vigente sigue siendo el mismo.
    """
    for stmt in DDL_PRECIOS_COMEDOR:
        cur.execute(stmt)


def main():
    """COM-106: punto de entrada manual; imprime un resumen de verificación."""
    conn = psycopg2.connect(DB_URL)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        aplicar(cur)
        conn.commit()
        cur.execute("""
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE comedor_id IS NULL) AS globales,
                   COUNT(*) FILTER (WHERE comedor_id IS NOT NULL) AS por_comedor
            FROM precios_venta;
        """)
        r = cur.fetchone()
        print("[COM-106] Migración aplicada. precios_venta:")
        print(f"  filas totales      : {r['total']}")
        print(f"  globales (NULL)    : {r['globales']}")
        print(f"  por comedor        : {r['por_comedor']}")
        print("[COM-106] Las filas globales conservan el precio vigente anterior; "
              "ningún comedor cambia de precio hasta que se registre uno propio (Parte 2).")
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == '__main__':
    main()