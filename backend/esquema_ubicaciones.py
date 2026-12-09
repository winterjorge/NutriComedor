"""
esquema_ubicaciones.py
Objetivo: DDL del modelo de ubicación geográfica normalizada (COM-27) y del
catálogo de ZONAS por distrito (COM-108a), incluyendo la imagen de mapa de
referencia por zona (COM-110).
Uso: Importado por db_bootstrap.py; aplicar_esquema_ubicaciones(cur) es idempotente.
Historial:
COM-27: catálogos departamentos/provincias/distritos/ubigeos + FK en municipalidades
    y comedores.
COM-108a: tabla zonas (distrito_id, nombre, tipo, estado_activo) + comedores.zona_id
    + backfill idempotente desde el texto legacy.
COM-110 (este archivo): columnas de mapa de referencia en zonas
    (mapa_imagen BYTEA, mapa_mime, mapa_nombre). Opcionales; se sirven por endpoint
    dedicado para no inflar los listados.
Referencia: tickets COM-27 / COM-108a / COM-110 (trazabilidad).
"""

DDL_DEPARTAMENTOS = """
CREATE TABLE IF NOT EXISTS departamentos (
    id SERIAL PRIMARY KEY,
    codigo VARCHAR(2) NOT NULL UNIQUE,
    nombre VARCHAR(100) NOT NULL,
    fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP - INTERVAL '5 hours'
);
"""
DDL_PROVINCIAS = """
CREATE TABLE IF NOT EXISTS provincias (
    id SERIAL PRIMARY KEY,
    departamento_id INT NOT NULL REFERENCES departamentos(id) ON DELETE CASCADE,
    codigo VARCHAR(4) NOT NULL UNIQUE,
    nombre VARCHAR(100) NOT NULL,
    fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP - INTERVAL '5 hours'
);
CREATE INDEX IF NOT EXISTS idx_provincias_departamento ON provincias(departamento_id);
"""
DDL_DISTRITOS = """
CREATE TABLE IF NOT EXISTS distritos (
    id SERIAL PRIMARY KEY,
    provincia_id INT NOT NULL REFERENCES provincias(id) ON DELETE CASCADE,
    codigo VARCHAR(6) NOT NULL UNIQUE,
    nombre VARCHAR(100) NOT NULL,
    fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP - INTERVAL '5 hours'
);
CREATE INDEX IF NOT EXISTS idx_distritos_provincia ON distritos(provincia_id);
"""
DDL_UBIGEOS = """
CREATE TABLE IF NOT EXISTS ubigeos (
    id SERIAL PRIMARY KEY,
    distrito_id INT NOT NULL REFERENCES distritos(id) ON DELETE CASCADE,
    codigo VARCHAR(6) NOT NULL UNIQUE,
    fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP - INTERVAL '5 hours'
);
CREATE INDEX IF NOT EXISTS idx_ubigeos_distrito ON ubigeos(distrito_id);
"""
DDL_ZONAS = """
CREATE TABLE IF NOT EXISTS zonas (
    id SERIAL PRIMARY KEY,
    distrito_id INT NOT NULL REFERENCES distritos(id) ON DELETE CASCADE,
    nombre VARCHAR(150) NOT NULL,
    tipo VARCHAR(20) NOT NULL DEFAULT 'asentamiento'
        CHECK (tipo IN ('asentamiento','urbanizacion')),
    estado_activo BOOLEAN NOT NULL DEFAULT TRUE,
    fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP - INTERVAL '5 hours',
    UNIQUE (distrito_id, nombre)
);
CREATE INDEX IF NOT EXISTS idx_zonas_distrito ON zonas(distrito_id);
"""
# COM-110: imagen de mapa de referencia (opcional) por zona.
DDL_ZONAS_MAPA = """
ALTER TABLE zonas
    ADD COLUMN IF NOT EXISTS mapa_imagen BYTEA,
    ADD COLUMN IF NOT EXISTS mapa_mime VARCHAR(60),
    ADD COLUMN IF NOT EXISTS mapa_nombre VARCHAR(160);
"""
DDL_COMEDORES_ZONA_FK = """
ALTER TABLE comedores
    ADD COLUMN IF NOT EXISTS zona_id INT REFERENCES zonas(id);
CREATE INDEX IF NOT EXISTS idx_comedores_zona ON comedores(zona_id);
"""
BACKFILL_ZONAS = [
    """
    INSERT INTO zonas (distrito_id, nombre, tipo)
    SELECT DISTINCT d.id, TRIM(c.zona),
           CASE WHEN TRIM(c.zona) ILIKE 'A.H%' OR TRIM(c.zona) ILIKE '%asentamiento%'
                THEN 'asentamiento' ELSE 'urbanizacion' END
    FROM comedores c
    JOIN distritos d ON LOWER(TRIM(d.nombre)) = LOWER(TRIM(c.distrito))
    WHERE c.zona IS NOT NULL AND TRIM(c.zona) <> ''
    ON CONFLICT (distrito_id, nombre) DO NOTHING;
    """,
    """
    UPDATE comedores c
    SET zona_id = z.id
    FROM zonas z
    JOIN distritos d ON d.id = z.distrito_id
    WHERE c.zona_id IS NULL
      AND c.zona IS NOT NULL AND TRIM(c.zona) <> ''
      AND LOWER(TRIM(c.zona)) = LOWER(TRIM(z.nombre))
      AND LOWER(TRIM(c.distrito)) = LOWER(TRIM(d.nombre));
    """,
]
DDL_MUNICIPALIDADES_UBICACION_FK = """
ALTER TABLE municipalidades
    ADD COLUMN IF NOT EXISTS departamento_id INT REFERENCES departamentos(id),
    ADD COLUMN IF NOT EXISTS provincia_id INT REFERENCES provincias(id),
    ADD COLUMN IF NOT EXISTS distrito_id INT REFERENCES distritos(id),
    ADD COLUMN IF NOT EXISTS ubigeo_id INT REFERENCES ubigeos(id);
CREATE INDEX IF NOT EXISTS idx_municipalidades_distrito ON municipalidades(distrito_id);
"""
DDL_COMEDORES_UBICACION_FK = """
ALTER TABLE comedores
    ADD COLUMN IF NOT EXISTS departamento_id INT REFERENCES departamentos(id),
    ADD COLUMN IF NOT EXISTS provincia_id INT REFERENCES provincias(id),
    ADD COLUMN IF NOT EXISTS distrito_id INT REFERENCES distritos(id);
CREATE INDEX IF NOT EXISTS idx_comedores_distrito ON comedores(distrito_id);
"""


def aplicar_esquema_ubicaciones(cur):
    """COM-27 + COM-108a + COM-110. Idempotente; el caller hace commit."""
    cur.execute(DDL_DEPARTAMENTOS)
    cur.execute(DDL_PROVINCIAS)
    cur.execute(DDL_DISTRITOS)
    cur.execute(DDL_UBIGEOS)
    cur.execute(DDL_MUNICIPALIDADES_UBICACION_FK)
    cur.execute(DDL_COMEDORES_UBICACION_FK)
    cur.execute(DDL_ZONAS)
    cur.execute(DDL_ZONAS_MAPA)
    cur.execute(DDL_COMEDORES_ZONA_FK)
    for sentencia in BACKFILL_ZONAS:
        cur.execute(sentencia)
