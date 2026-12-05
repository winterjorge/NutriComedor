"""
esquema_ubicaciones.py
Objetivo: DDL del modelo de ubicación geográfica normalizada (COM-27): tablas
departamentos, provincias, distritos y ubigeos, y las columnas de clave
foránea que vinculan las tablas municipalidades y comedores a esta nueva
fuente única de verdad geográfica.
COM-108a: catálogo de ZONAS por distrito (asentamiento humano / urbanización)
y la columna comedores.zona_id, conservando el texto legacy `zona` como cache.
Uso: Importado por db_bootstrap.py, que ejecuta `aplicar_esquema_ubicaciones(cur)`
DESPUÉS de crear las tablas municipalidades y comedores (ver Parte 3).
Nota: Todas las sentencias son idempotentes (IF NOT EXISTS / ADD COLUMN IF NOT EXISTS /
ON CONFLICT DO NOTHING / UPDATE condicional), por lo que pueden ejecutarse en cada
arranque sin efectos secundarios.
Historial:
COM-27: catálogos geográficos + FK en municipalidades y comedores.
COM-108a (este archivo): tabla zonas (distrito_id, nombre, tipo, estado_activo) con
unicidad (distrito_id, nombre); comedores.zona_id nullable; backfill idempotente que
siembra zonas desde el texto legacy `zona` y enlaza zona_id. El backfill usa el
nombre de distrito por texto (no el FK) para poder enlazar incluso en volúmenes
donde el FK geográfico de comedores aún no se ha resuelto (ese backfill ocurre en
un paso posterior del bootstrap); en el siguiente arranque converge igual.
Referencia: tickets COM-27 / COM-108a (solo trazabilidad).
"""

# COM-108b: migración del padrón por comedor + parámetros de monitoreo.
from esquema_monitoreo import aplicar as aplicar_esquema_monitoreo

# =========================================================================
# DDL: Catálogo de departamentos del Perú
# =========================================================================
DDL_DEPARTAMENTOS = """
CREATE TABLE IF NOT EXISTS departamentos (
id SERIAL PRIMARY KEY,
codigo VARCHAR(2) NOT NULL UNIQUE,
nombre VARCHAR(100) NOT NULL,
fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP - INTERVAL '5 hours'
);
"""
# =========================================================================
# DDL: Catálogo de provincias
# =========================================================================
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
# =========================================================================
# DDL: Catálogo de distritos
# =========================================================================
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
# =========================================================================
# DDL: Catálogo de ubigeos
# =========================================================================
DDL_UBIGEOS = """
CREATE TABLE IF NOT EXISTS ubigeos (
id SERIAL PRIMARY KEY,
distrito_id INT NOT NULL REFERENCES distritos(id) ON DELETE CASCADE,
codigo VARCHAR(6) NOT NULL UNIQUE,
fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP - INTERVAL '5 hours'
);
CREATE INDEX IF NOT EXISTS idx_ubigeos_distrito ON ubigeos(distrito_id);
"""
# =========================================================================
# COM-108a: Catálogo de ZONAS por distrito (A.H. / urbanización).
# Fuente de verdad para el monitoreo municipal por zonas; el texto legacy
# comedores.zona se conserva como cache de presentación.
# =========================================================================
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
# =========================================================================
# COM-108a: FK de zona en comedores (nullable; el texto zona queda como cache).
# =========================================================================
DDL_COMEDORES_ZONA_FK = """
ALTER TABLE comedores
ADD COLUMN IF NOT EXISTS zona_id INT REFERENCES zonas(id);
CREATE INDEX IF NOT EXISTS idx_comedores_zona ON comedores(zona_id);
"""
# =========================================================================
# COM-108a: backfill idempotente. Siembra zonas desde el texto legacy y enlaza
# zona_id. Usa el nombre de distrito por texto para no depender del FK geográfico
# de comedores (que se resuelve en un paso posterior del bootstrap).
# =========================================================================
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
# =========================================================================
# FK hacia la ubicación geográfica en municipalidades (COM-27).
# =========================================================================
DDL_MUNICIPALIDADES_UBICACION_FK = """
ALTER TABLE municipalidades
ADD COLUMN IF NOT EXISTS departamento_id INT REFERENCES departamentos(id),
ADD COLUMN IF NOT EXISTS provincia_id INT REFERENCES provincias(id),
ADD COLUMN IF NOT EXISTS distrito_id INT REFERENCES distritos(id),
ADD COLUMN IF NOT EXISTS ubigeo_id INT REFERENCES ubigeos(id);
CREATE INDEX IF NOT EXISTS idx_municipalidades_distrito ON municipalidades(distrito_id);
"""
# =========================================================================
# FK hacia la ubicación geográfica en comedores (COM-27).
# =========================================================================
DDL_COMEDORES_UBICACION_FK = """
ALTER TABLE comedores
ADD COLUMN IF NOT EXISTS departamento_id INT REFERENCES departamentos(id),
ADD COLUMN IF NOT EXISTS provincia_id INT REFERENCES provincias(id),
ADD COLUMN IF NOT EXISTS distrito_id INT REFERENCES distritos(id);
CREATE INDEX IF NOT EXISTS idx_comedores_distrito ON comedores(distrito_id);
"""


def aplicar_esquema_ubicaciones(cur):
    """
    COM-27 + COM-108a: Crea los catálogos geográficos, agrega las FK a municipalidades
    y comedores, y crea el catálogo de zonas + comedores.zona_id con backfill.
    Es idempotente. El caller (db_bootstrap) es responsable del commit y de invocar
    esta función DESPUÉS de que existan las tablas municipalidades y comedores.
    """
    # 1. Tablas del catálogo geográfico (sin dependencias previas)
    cur.execute(DDL_DEPARTAMENTOS)
    cur.execute(DDL_PROVINCIAS)
    cur.execute(DDL_DISTRITOS)
    cur.execute(DDL_UBIGEOS)
    # 2. Columnas FK en municipalidades y comedores
    cur.execute(DDL_MUNICIPALIDADES_UBICACION_FK)
    cur.execute(DDL_COMEDORES_UBICACION_FK)
    # 3. COM-108a: catálogo de zonas + FK en comedores + backfill idempotente
    cur.execute(DDL_ZONAS)
    cur.execute(DDL_COMEDORES_ZONA_FK)
    for sentencia in BACKFILL_ZONAS:
        cur.execute(sentencia)
    # COM-108b: padrón por comedor + backfill + parámetros de monitoreo.
    aplicar_esquema_monitoreo(cur)
