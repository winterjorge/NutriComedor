/**
 * components/comedores/GestionZonasView.jsx
 * Objetivo: COM-110: pantalla de CONFIGURACIÓN DE ZONAS POR DISTRITO, montada como
 * pestaña propia bajo la categoría "Configuración" del menú lateral (junto a
 * Comedores y Usuarios), en reemplazo del botón/modal que vivía dentro del monitoreo.
 * Reglas de alcance (decisión de diseño COM-110):
 *   * Perfil ADMINISTRATIVO (municipal): SOLO ve y gestiona las zonas del distrito
 *     activo de su cuenta (resuelto por backend vía getDistritosPermitidosZonas).
 *     Si tiene un único distrito, queda fijo y se muestra como etiqueta.
 *   * Perfil SISTEMA (Admin de Sistemas): elige Departamento -> Provincia -> Distrito
 *     con la misma cascada geográfica del alta de comedores, y gestiona cualquier distrito.
 *   * Perfil COMEDOR (directivo/operativo): sin permiso; se muestra aviso (el backend
 *     además rechaza cualquier escritura fuera de su alcance).
 * Funciones: crear/editar/activar zonas del distrito y asignar cada comedor del
 * distrito a una zona (o dejarlo sin zona). La asignación usa el endpoint
 * /comedores/zonas/asignar, gateado por distrito en backend.
 * Uso: Montada por App.jsx en la pestaña "Configurar Zonas" (módulo 'monitoreo_municipal').
 * Referencia: ticket COM-110 (trazabilidad). COM-108c v2: origen del modal reutilizado.
 */
import React, { useState, useEffect, useCallback } from 'react';
import {
  MapPin, Plus, Loader2, AlertCircle, Check, Pencil, Store, X
} from 'lucide-react';
import { api } from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import { SelectorUbicacionCascada } from '../common/SelectorUbicacionCascada';
import { ModalExito } from '../common/ModalExito';

const UBICACION_INICIAL = {
  departamento_id: null,
  provincia_id: null,
  distrito_id: null,
  municipalidad_id: null,
};

export const GestionZonasView = () => {
  const { usuario, seleccion } = useAuth();
  const perfil = seleccion?.perfil;   // 'SISTEMA' | 'ADMINISTRATIVO' | 'COMEDOR'

  const [distritosPermitidos, setDistritosPermitidos] = useState([]);
  const [distritoId, setDistritoId] = useState(null);
  const [ubicacion, setUbicacion] = useState(UBICACION_INICIAL);   // solo SISTEMA
  const [zonas, setZonas] = useState([]);
  const [comedores, setComedores] = useState([]);
  const [cargando, setCargando] = useState(true);
  const [error, setError] = useState('');
  const [exito, setExito] = useState('');

  // Formulario de zona (crear / editar)
  const [nombre, setNombre] = useState('');
  const [tipo, setTipo] = useState('asentamiento');
  const [editandoId, setEditandoId] = useState(null);
  const [guardando, setGuardando] = useState(false);

  // ---------- Distritos permitidos según perfil ----------
  useEffect(() => {
    if (perfil === 'ADMINISTRATIVO') {
      api.getDistritosPermitidosZonas(usuario.id)
        .then(d => {
          setDistritosPermitidos(d || []);
          if ((d || []).length === 1) setDistritoId(d[0].id);
          if ((d || []).length === 0) setError('Su cuenta no tiene distritos asignados para gestionar zonas.');
        })
        .catch(e => setError(e.message));
    } else if (perfil === 'SISTEMA') {
      setDistritosPermitidos([]);   // sin restricción: usa la cascada
    } else {
      setCargando(false);
    }
  }, [perfil, usuario.id]);

  // SISTEMA: el distrito efectivo sigue a la cascada geográfica
  useEffect(() => {
    if (perfil === 'SISTEMA') setDistritoId(ubicacion.distrito_id || null);
  }, [ubicacion.distrito_id, perfil]);

  // ---------- Carga de zonas y comedores del distrito ----------
  const cargarDatos = useCallback(async () => {
    if (!distritoId) { setZonas([]); setComedores([]); setCargando(false); return; }
    setCargando(true);
    setError('');
    try {
      const [z, c] = await Promise.all([
        api.getZonas(distritoId),
        api.getComedores(),
      ]);
      setZonas(z || []);
      setComedores((c || []).filter(x => x.distrito_id === distritoId));
    } catch (e) {
      setError(e.message);
    } finally {
      setCargando(false);
    }
  }, [distritoId]);

  useEffect(() => { cargarDatos(); }, [cargarDatos]);

  // ---------- Operaciones ----------
  const guardarZona = async () => {
    const n = nombre.trim();
    if (!n) { setError('Escriba el nombre de la zona.'); return; }
    if (!distritoId) { setError('Seleccione primero un distrito.'); return; }
    setGuardando(true);
    setError('');
    try {
      if (editandoId !== null) {
        await api.updateZona(editandoId, { usuario_solicitante_id: usuario.id, nombre: n, tipo });
        setExito('Zona actualizada.');
      } else {
        await api.createZona({ usuario_solicitante_id: usuario.id, distrito_id: distritoId, nombre: n, tipo });
        setExito('Zona creada.');
      }
      setNombre(''); setTipo('asentamiento'); setEditandoId(null);
      await cargarDatos();
    } catch (e) {
      setError(e.message);
    } finally {
      setGuardando(false);
    }
  };

  const toggleActiva = async (z) => {
    setError('');
    try {
      await api.updateZona(z.id, { usuario_solicitante_id: usuario.id, estado_activo: !z.estado_activo });
      await cargarDatos();
    } catch (e) {
      setError(e.message);
    }
  };

  const asignar = async (comedorId, zonaIdValor) => {
    setError('');
    try {
      await api.asignarZonaComedor({
        usuario_solicitante_id: usuario.id,
        comedor_id: comedorId,
        zona_id: zonaIdValor === '' ? null : Number(zonaIdValor),
      });
      setExito('Zona del comedor actualizada.');
      await cargarDatos();
    } catch (e) {
      setError(e.message);
    }
  };

  // ---------- Render ----------
  if (perfil === 'COMEDOR') {
    return (
      <div className="p-10 text-center bg-white border border-slate-200 rounded-xl">
        <MapPin size={30} className="text-slate-300 mx-auto mb-3" />
        <p className="text-sm text-slate-500">
          La configuración de zonas está disponible solo para el personal municipal
          y el Administrador de Sistemas.
        </p>
      </div>
    );
  }

  return (
    <div className="animate-in fade-in duration-300 space-y-5">
      <div>
        <h2 className="text-xl font-bold text-slate-800 flex items-center gap-2">
          <MapPin className="text-emerald-600" size={22} /> Configuración de Zonas por Distrito
        </h2>
        <p className="text-sm text-slate-500">
          Cree las zonas (asentamientos o urbanizaciones) del distrito y asigne cada comedor a su zona.
        </p>
      </div>

      {error && (
        <div className="p-3 bg-red-50 border border-red-200 rounded-lg text-red-700 flex items-center gap-2 text-sm">
          <AlertCircle size={16} /> {error}
        </div>
      )}

      {/* Selector de distrito según perfil */}
      <div className="bg-white border border-slate-200 rounded-xl p-4">
        {perfil === 'SISTEMA' ? (
          <>
            <label className="flex items-center gap-1 text-xs font-semibold text-slate-600 mb-1">
              <MapPin size={12} className="text-emerald-600" /> Ubicación geográfica del distrito *
            </label>
            <SelectorUbicacionCascada
              valores={ubicacion}
              onCambiar={setUbicacion}
              mostrarMunicipalidad={false}
            />
          </>
        ) : (
          distritosPermitidos.length > 1 ? (
            <>
              <label className="text-xs font-semibold text-slate-600 mb-1 block">Distrito de su municipalidad</label>
              <select
                value={distritoId ?? ''}
                onChange={(e) => { setDistritoId(e.target.value === '' ? null : Number(e.target.value)); setEditandoId(null); setNombre(''); }}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm bg-white outline-none focus:ring-2 focus:ring-emerald-500">
                {distritosPermitidos.map(d => <option key={d.id} value={d.id}>{d.nombre}</option>)}
              </select>
            </>
          ) : (
            <p className="text-sm text-slate-700">
              Distrito de trabajo:{' '}
              <span className="font-bold">{distritosPermitidos[0]?.nombre || '—'}</span>
              <span className="text-xs text-slate-400 ml-2">(fijo según su cuenta municipal)</span>
            </p>
          )
        )}
      </div>

      {distritoId !== null && (
        cargando ? (
          <div className="p-10 text-center text-emerald-600"><Loader2 className="animate-spin mx-auto" size={26} /></div>
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {/* Catálogo de zonas del distrito */}
            <div className="bg-white border border-slate-200 rounded-xl p-4">
              <p className="text-sm font-bold text-slate-700 mb-2">Zonas del distrito</p>
              <div className="flex flex-wrap gap-2 mb-3">
                <input
                  value={nombre}
                  onChange={(e) => setNombre(e.target.value)}
                  placeholder={editandoId !== null ? 'Nuevo nombre de la zona' : 'Nueva zona (ej. A.H. Las Flores)'}
                  className="flex-1 min-w-[160px] px-3 py-1.5 border border-slate-300 rounded-lg text-xs outline-none focus:ring-2 focus:ring-emerald-500" />
                <select value={tipo} onChange={(e) => setTipo(e.target.value)}
                  className="px-2 py-1.5 border border-slate-300 rounded-lg text-xs bg-white">
                  <option value="asentamiento">Asentamiento</option>
                  <option value="urbanizacion">Urbanización</option>
                </select>
                <button onClick={guardarZona} disabled={guardando}
                  className="px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg text-xs font-bold disabled:opacity-50 flex items-center gap-1">
                  {guardando ? <Loader2 className="animate-spin" size={12} /> : (editandoId !== null ? <Check size={12} /> : <Plus size={12} />)}
                  {editandoId !== null ? 'Guardar' : 'Crear'}
                </button>
                {editandoId !== null && (
                  <button onClick={() => { setEditandoId(null); setNombre(''); setTipo('asentamiento'); }}
                    className="px-2 py-1.5 bg-slate-100 hover:bg-slate-200 rounded-lg text-xs flex items-center gap-1">
                    <X size={12} /> Cancelar
                  </button>
                )}
              </div>
              <div className="space-y-1 max-h-72 overflow-y-auto">
                {zonas.length === 0 ? (
                  <p className="text-xs text-slate-400 italic">Sin zonas en este distrito. Cree la primera arriba.</p>
                ) : zonas.map(z => (
                  <div key={z.id} className="flex items-center gap-2 p-2 bg-slate-50 rounded-lg">
                    <span className={`w-2 h-2 rounded-full ${z.estado_activo ? 'bg-emerald-500' : 'bg-slate-300'}`} />
                    <span className="text-xs font-semibold text-slate-700 flex-1">{z.nombre}</span>
                    <span className="text-[10px] text-slate-400 capitalize">{z.tipo}</span>
                    <button onClick={() => { setEditandoId(z.id); setNombre(z.nombre); setTipo(z.tipo); }}
                      className="p-1 text-slate-500 hover:text-slate-700" title="Editar"><Pencil size={12} /></button>
                    <button onClick={() => toggleActiva(z)}
                      className="text-[10px] px-2 py-0.5 rounded-full bg-slate-200 hover:bg-slate-300 text-slate-600">
                      {z.estado_activo ? 'Desactivar' : 'Activar'}
                    </button>
                  </div>
                ))}
              </div>
            </div>

            {/* Asignación de comedores del distrito */}
            <div className="bg-white border border-slate-200 rounded-xl p-4">
              <p className="text-sm font-bold text-slate-700 mb-2 flex items-center gap-1">
                <Store size={14} className="text-emerald-600" /> Comedores del distrito
              </p>
              <div className="space-y-2 max-h-72 overflow-y-auto">
                {comedores.length === 0 ? (
                  <p className="text-xs text-slate-400 italic">Sin comedores registrados en este distrito.</p>
                ) : comedores.map(c => (
                  <div key={c.id} className="flex items-center gap-2">
                    <span className="text-xs text-slate-700 flex-1 truncate" title={c.nombre}>{c.nombre}</span>
                    <select
                      value={c.zona_id ?? ''}
                      onChange={(e) => asignar(c.id, e.target.value)}
                      className="px-2 py-1 border border-slate-300 rounded-lg text-xs bg-white max-w-[170px]">
                      <option value="">— Sin zona —</option>
                      {zonas.filter(z => z.estado_activo).map(z => (
                        <option key={z.id} value={z.id}>{z.nombre}</option>
                      ))}
                    </select>
                  </div>
                ))}
              </div>
              <p className="text-[10px] text-slate-400 mt-2">
                Los comedores sin zona aparecen en el monitoreo agrupados como "Sin zona asignada".
              </p>
            </div>
          </div>
        )
      )}

      <ModalExito isOpen={!!exito} onClose={() => setExito('')} mensaje={exito} />
    </div>
  );
};