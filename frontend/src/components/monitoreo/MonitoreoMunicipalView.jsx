/**
 * components/monitoreo/MonitoreoMunicipalView.jsx
 * Objetivo: COM-108c + COM-110: monitoreo MUNICIPAL EJECUTIVO de tres niveles para
 * usuarios gerenciales: tarjetas de números grandes, barras de progreso, semáforos
 * y alertas en lenguaje natural con acción sugerida.
 * COM-110 (este archivo): navegación por SELECTORES en lugar de solo drill-down:
 *   * Selector de ZONA: "Todas las zonas" (vista general por defecto) o una zona.
 *   * Selector de COMEDOR: habilitado al elegir zona; "Todos" o un comedor específico.
 *   * Por defecto (sin zona) muestra los gráficos generales del distrito.
 *   * Se RETIRA el botón/modal "Configurar zonas": esa gestión vive ahora en la
 *     pestaña "Configurar Zonas" bajo Configuración (GestionZonasView, COM-110).
 * Niveles de contenido:
 *   zonas   -> totales del distrito + tarjetas por zona (peor semáforo primero).
 *   zona    -> totales de la zona + tabla de comedores ordenada por criticidad.
 *   comedor -> KPIs + barra de avance vs PLAN VIGENTE + menú del día + alertas +
 *              desglose por tipo + últimas atenciones.
 * Decisiones de diseño vigentes:
 *   * El "esperado" es la planificación VIGENTE del día (no promedios históricos).
 *   * Barra de progreso, NO curva horaria (el comedor opera 11:30-13:30).
 *   * Polling de 60 s con rótulo "actualizado hace X s" y refresco manual silencioso.
 *   * Exportación CSV del nivel visible.
 * Uso: Montada por App.jsx en la pestaña "Monitoreo Municipal"
 *      (módulo 'monitoreo_municipal', categoría Inteligencia).
 * Referencia: tickets COM-108c / COM-110 (trazabilidad).
 */
import React, { useState, useEffect, useCallback, useRef } from 'react';
import {
  Map, RefreshCw, Loader2, AlertCircle, Download, Clock, AlertTriangle,
  Utensils, CheckCircle
} from 'lucide-react';
import { api } from '../../services/api';
import { useAuth } from '../../context/AuthContext';

// Semáforo ejecutivo: color + etiqueta gerencial.
const SEM = {
  VERDE: { dot: 'bg-emerald-500', text: 'text-emerald-700', chip: 'bg-emerald-100 text-emerald-700', bar: 'bg-emerald-500', label: 'En meta' },
  AMBAR: { dot: 'bg-amber-500', text: 'text-amber-700', chip: 'bg-amber-100 text-amber-700', bar: 'bg-amber-500', label: 'Requiere atención' },
  ROJO: { dot: 'bg-red-500', text: 'text-red-700', chip: 'bg-red-100 text-red-700', bar: 'bg-red-500', label: 'Crítico' },
  GRIS: { dot: 'bg-slate-400', text: 'text-slate-600', chip: 'bg-slate-100 text-slate-600', bar: 'bg-slate-400', label: 'Sin datos' },
};
const ESTADO_LABEL = {
  POR_ABRIR: 'Por abrir',
  EN_CURSO: 'En curso',
  SIN_REGISTRO: 'Sin registro',
  ATENDIENDO: 'Atendiendo',
  SIN_PLAN: 'Sin plan vigente',
};
const fmtSoles = (v) => `S/ ${Number(v || 0).toFixed(2)}`;

// Barra de progreso gerencial: real vs esperado del plan vigente del día.
const BarraAvance = ({ real, esperado, pct, semaforo, grande = false }) => {
  const s = SEM[semaforo] || SEM.GRIS;
  if (esperado === null || esperado === undefined) {
    return <p className="text-xs text-slate-400 italic">Sin plan vigente para este día</p>;
  }
  const ancho = Math.max(0, Math.min(100, pct || 0));
  return (
    <div>
      <div className={`w-full bg-slate-100 rounded-full overflow-hidden ${grande ? 'h-4' : 'h-2'}`}>
        <div className={`h-full rounded-full ${s.bar} transition-all`} style={{ width: `${ancho}%` }} />
      </div>
      <p className={`mt-1 ${grande ? 'text-sm' : 'text-[11px]'} text-slate-600`}>
        <span className="font-bold">{real}</span> / {esperado} raciones
        {pct !== null && pct !== undefined && <span className={`ml-2 font-bold ${s.text}`}>{pct}%</span>}
      </p>
    </div>
  );
};

const ChipSemaforo = ({ semaforo, estado }) => {
  const s = SEM[semaforo] || SEM.GRIS;
  return (
    <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-bold ${s.chip}`}>
      <span className={`w-2 h-2 rounded-full ${s.dot}`} />
      {ESTADO_LABEL[estado] || s.label}
    </span>
  );
};

const TarjetaKPI = ({ titulo, valor, sub }) => (
  <div className="bg-white border border-slate-200 rounded-xl p-4">
    <p className="text-[11px] font-semibold text-slate-500 uppercase tracking-wide">{titulo}</p>
    <p className="text-2xl font-black text-slate-800 mt-1">{valor}</p>
    {sub && <p className="text-[11px] text-slate-400 mt-0.5">{sub}</p>}
  </div>
);

export const MonitoreoMunicipalView = () => {
  const { usuario } = useAuth();
  const hoy = new Date().toISOString().slice(0, 10);

  const [fecha, setFecha] = useState(hoy);
  // COM-110: selectores de alcance (null = vista general / todos)
  const [zonaSel, setZonaSel] = useState(null);
  const [comedorSel, setComedorSel] = useState(null);
  const [zonasLista, setZonasLista] = useState([]);
  const [comedoresDeZona, setComedoresDeZona] = useState([]);

  const [datos, setDatos] = useState(null);
  const [cargando, setCargando] = useState(true);
  const [refrescando, setRefrescando] = useState(false);
  const [error, setError] = useState('');
  const [ultimaCarga, setUltimaCarga] = useState(null);
  const [haceSeg, setHaceSeg] = useState(0);
  const enVuelo = useRef(false);

  const cargar = useCallback(async (silencioso = false) => {
    if (enVuelo.current) return;
    enVuelo.current = true;
    if (silencioso) setRefrescando(true);
    else setCargando(true);
    setError('');
    try {
      // Siempre se trae el resumen por zonas: alimenta el selector y la vista general.
      const resZ = await api.getMonitoreoZonas(usuario.id, fecha);
      setZonasLista(resZ?.zonas || []);
      if (comedorSel) {
        const d = await api.getMonitoreoComedorDia(usuario.id, comedorSel, fecha);
        setDatos({ ...d, __nivel: 'comedor' });
      } else if (zonaSel) {
        const d = await api.getMonitoreoZonaDetalle(usuario.id, zonaSel, fecha);
        setComedoresDeZona(d?.comedores || []);
        setDatos({ ...d, __nivel: 'zona' });
      } else {
        setComedoresDeZona([]);
        setDatos({ ...resZ, __nivel: 'zonas' });
      }
      setUltimaCarga(Date.now());
    } catch (e) {
      setError(e.message);
      if (!silencioso) setDatos(null);
    } finally {
      enVuelo.current = false;
      setCargando(false);
      setRefrescando(false);
    }
  }, [usuario.id, fecha, zonaSel, comedorSel]);

  useEffect(() => { cargar(false); }, [cargar]);

  // Polling de 60 s (silencioso).
  useEffect(() => {
    const t = setInterval(() => cargar(true), 60000);
    return () => clearInterval(t);
  }, [cargar]);

  // Rótulo "actualizado hace X s".
  useEffect(() => {
    const t = setInterval(() => {
      setHaceSeg(ultimaCarga ? Math.floor((Date.now() - ultimaCarga) / 1000) : 0);
    }, 1000);
    return () => clearInterval(t);
  }, [ultimaCarga]);

  // COM-110: cambios de alcance resetean el nivel inferior.
  const cambiarZona = (v) => {
    setZonaSel(v === '' ? null : Number(v));
    setComedorSel(null);
    setComedoresDeZona([]);
  };
  const cambiarComedor = (v) => {
    setComedorSel(v === '' ? null : Number(v));
  };

  const exportarCSV = () => {
    if (!datos) return;
    const nivel = datos.__nivel;
    const filas = [];
    if (nivel === 'zonas') {
      filas.push(['zona', 'tipo', 'comedores_total', 'comedores_activos', 'raciones_hoy',
        'raciones_esperadas', 'avance_pct', 'recaudacion_hoy', 'alertas', 'semaforo']);
      (datos.zonas || []).forEach(z => filas.push([
        z.zona_nombre, z.zona_tipo || '', z.comedores_total, z.comedores_activos,
        z.raciones_hoy, z.raciones_esperadas ?? '', z.avance_pct ?? '',
        z.recaudacion_hoy, z.n_alertas, z.semaforo]));
    } else if (nivel === 'zona') {
      filas.push(['comedor', 'zona', 'estado', 'raciones_hoy', 'raciones_esperadas',
        'avance_pct', 'recaudacion_hoy', 'ultima_atencion', 'alertas', 'semaforo']);
      (datos.comedores || []).forEach(c => filas.push([
        c.comedor_nombre, c.zona_nombre, c.estado, c.raciones_hoy,
        c.raciones_esperadas ?? '', c.avance_pct ?? '', c.recaudacion_hoy,
        c.ultima_atencion ?? '', (c.alertas || []).length, c.semaforo]));
    } else {
      const k = datos.kpis || {};
      filas.push(['comedor', 'fecha', 'estado', 'raciones_hoy', 'raciones_esperadas',
        'avance_pct', 'recaudacion_hoy', 'tarifa_promedio_pagantes', 'semaforo']);
      filas.push([datos.comedor_nombre, datos.fecha, k.estado, k.raciones_hoy,
        k.raciones_esperadas ?? '', k.avance_pct ?? '', k.recaudacion_hoy,
        k.tarifa_promedio_pagantes ?? '', k.semaforo]);
      filas.push([]);
      filas.push(['tipo', 'raciones', 'recaudacion']);
      Object.entries(datos.desglose_tipos || {}).forEach(([t, v]) =>
        filas.push([t, v.raciones, v.recaudacion]));
    }
    const csv = filas.map(f => f.map(x => `"${String(x ?? '').replace(/"/g, '""')}"`).join(';')).join('\n');
    const blob = new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8;' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `monitoreo_${datos.__nivel}_${datos.fecha || fecha}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  const nivel = datos?.__nivel;
  const tot = datos?.totales;
  const kpis = datos?.kpis;

  return (
    <div className="animate-in fade-in duration-300 space-y-5">
      {/* Encabezado ejecutivo */}
      <div className="flex flex-wrap justify-between items-center gap-3">
        <div>
          <h2 className="text-xl font-bold text-slate-800 flex items-center gap-2">
            <Map className="text-emerald-600" size={22} /> Monitoreo del distrito
          </h2>
          <p className="text-sm text-slate-500">
            Avance del día contra el menú planificado, recaudación y alertas con acción sugerida.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input type="date" value={fecha} max={hoy}
            onChange={(e) => { setFecha(e.target.value || hoy); }}
            className="px-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-emerald-500" />
          <span className="flex items-center gap-1 text-[11px] text-slate-500 bg-slate-100 px-2.5 py-1.5 rounded-lg">
            <Clock size={12} />
            {ultimaCarga ? `actualizado hace ${haceSeg} s` : 'cargando…'}
            {refrescando && <Loader2 size={12} className="animate-spin ml-1" />}
          </span>
          <button onClick={() => cargar(true)} disabled={refrescando}
            className="p-2 bg-slate-100 hover:bg-slate-200 rounded-lg text-slate-600 transition-colors disabled:opacity-50"
            title="Actualizar ahora">
            <RefreshCw size={15} className={refrescando ? 'animate-spin' : ''} />
          </button>
          <button onClick={exportarCSV} disabled={!datos}
            className="flex items-center gap-1.5 px-3 py-2 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg text-xs font-bold transition-colors disabled:opacity-50"
            title="Exportar el nivel visible a CSV">
            <Download size={14} /> Exportar CSV
          </button>
        </div>
      </div>

      {/* COM-110: selectores de alcance (zona y comedor) */}
      <div className="bg-white border border-slate-200 rounded-xl p-3 flex flex-wrap items-end gap-3">
        <div className="min-w-[220px] flex-1">
          <label className="text-xs font-semibold text-slate-600 mb-1 block">Zona</label>
          <select
            value={zonaSel ?? ''}
            onChange={(e) => cambiarZona(e.target.value)}
            className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm bg-white outline-none focus:ring-2 focus:ring-emerald-500">
            <option value="">Todas las zonas (vista general)</option>
            {zonasLista.map(z => (
              <option key={z.zona_id} value={z.zona_id}>{z.zona_nombre}</option>
            ))}
          </select>
        </div>
        <div className="min-w-[220px] flex-1">
          <label className="text-xs font-semibold text-slate-600 mb-1 block">Comedor</label>
          <select
            value={comedorSel ?? ''}
            onChange={(e) => cambiarComedor(e.target.value)}
            disabled={!zonaSel}
            className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm bg-white outline-none focus:ring-2 focus:ring-emerald-500 disabled:bg-slate-100 disabled:text-slate-400">
            <option value="">Todos los comedores de la zona</option>
            {comedoresDeZona.map(c => (
              <option key={c.comedor_id} value={c.comedor_id}>{c.comedor_nombre}</option>
            ))}
            {comedorSel && !comedoresDeZona.some(c => c.comedor_id === comedorSel) && datos?.comedor_id === comedorSel && (
              <option value={comedorSel}>{datos.comedor_nombre}</option>
            )}
          </select>
        </div>
        <p className="text-[11px] text-slate-400 pb-2">
          {comedorSel
            ? 'Viendo el detalle de un comedor.'
            : zonaSel
              ? 'Viendo el consolidado de una zona.'
              : 'Vista general del distrito (sin filtro de zona).'}
        </p>
      </div>

      {error && (
        <div className="p-3 bg-red-50 border border-red-200 rounded-lg text-red-700 flex items-center gap-2 text-sm">
          <AlertCircle size={16} /> {error}
        </div>
      )}

      {cargando && !datos ? (
        <div className="p-16 text-center text-emerald-600">
          <Loader2 className="animate-spin mx-auto" size={30} />
        </div>
      ) : !datos ? (
        <p className="p-10 text-center text-sm text-slate-400 bg-white border border-slate-200 rounded-xl">
          Sin datos de monitoreo para su alcance en esta fecha.
        </p>
      ) : (
        <>
          {/* ===== NIVEL GENERAL: ZONAS ===== */}
          {nivel === 'zonas' && (
            <div className="space-y-4">
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                <TarjetaKPI titulo="Comedores activos" valor={`${tot.comedores_activos} / ${tot.comedores_total}`} sub="con atenciones registradas hoy" />
                <TarjetaKPI titulo="Raciones servidas" valor={tot.raciones_hoy} sub={tot.raciones_esperadas ? `esperadas: ${tot.raciones_esperadas}` : 'sin plan vigente'} />
                <TarjetaKPI titulo="Recaudación del día" valor={fmtSoles(tot.recaudacion_hoy)} />
                <TarjetaKPI titulo="Alertas abiertas" valor={tot.n_alertas} sub="con acción sugerida" />
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {(datos.zonas || []).map(z => {
                  const s = SEM[z.semaforo] || SEM.GRIS;
                  return (
                    <button key={z.zona_id} onClick={() => cambiarZona(z.zona_id)}
                      className="text-left bg-white border border-slate-200 rounded-xl p-4 hover:border-emerald-400 hover:shadow-sm transition-all">
                      <div className="flex items-center gap-2 mb-2">
                        <span className={`w-3 h-3 rounded-full ${s.dot}`} />
                        <p className="font-bold text-slate-800">{z.zona_nombre}</p>
                        {z.zona_tipo && (
                          <span className="text-[10px] px-2 py-0.5 rounded-full bg-slate-100 text-slate-500 font-semibold capitalize">{z.zona_tipo}</span>
                        )}
                        <span className="ml-auto text-[10px] text-emerald-700 font-bold">Ver zona →</span>
                      </div>
                      <p className="text-3xl font-black text-slate-800">{z.raciones_hoy}
                        <span className="text-sm font-semibold text-slate-400 ml-2">raciones hoy</span>
                      </p>
                      <div className="mt-2">
                        <BarraAvance real={z.raciones_hoy} esperado={z.raciones_esperadas} pct={z.avance_pct} semaforo={z.semaforo} />
                      </div>
                      <div className="flex items-center gap-3 mt-3 text-[11px] text-slate-500">
                        <span>{z.comedores_activos}/{z.comedores_total} comedores activos</span>
                        <span className="font-semibold">{fmtSoles(z.recaudacion_hoy)}</span>
                        {z.n_alertas > 0 && (
                          <span className="ml-auto px-2 py-0.5 rounded-full bg-red-100 text-red-700 font-bold">
                            {z.n_alertas} alerta{z.n_alertas > 1 ? 's' : ''}
                          </span>
                        )}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* ===== NIVEL ZONA ===== */}
          {nivel === 'zona' && (
            <div className="space-y-4">
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                <TarjetaKPI titulo="Comedores activos" valor={`${tot.comedores_activos} / ${tot.comedores_total}`} />
                <TarjetaKPI titulo="Raciones servidas" valor={tot.raciones_hoy} sub={tot.raciones_esperadas ? `esperadas: ${tot.raciones_esperadas}` : 'sin plan vigente'} />
                <TarjetaKPI titulo="Recaudación" valor={fmtSoles(tot.recaudacion_hoy)} />
                <TarjetaKPI titulo="Alertas" valor={tot.n_alertas} />
              </div>
              <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
                <table className="w-full text-left text-sm">
                  <thead>
                    <tr className="bg-slate-100 text-slate-600">
                      <th className="p-3 font-semibold">Comedor</th>
                      <th className="p-3 font-semibold">Estado</th>
                      <th className="p-3 font-semibold min-w-[180px]">Avance del día</th>
                      <th className="p-3 font-semibold text-right">Recaudación</th>
                      <th className="p-3 font-semibold">Última atención</th>
                      <th className="p-3 font-semibold text-center">Alertas</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200">
                    {(datos.comedores || []).map(c => (
                      <tr key={c.comedor_id} onClick={() => cambiarComedor(c.comedor_id)}
                        className="hover:bg-emerald-50 cursor-pointer transition-colors">
                        <td className="p-3 font-semibold text-slate-800">{c.comedor_nombre}</td>
                        <td className="p-3"><ChipSemaforo semaforo={c.semaforo} estado={c.estado} /></td>
                        <td className="p-3">
                          <BarraAvance real={c.raciones_hoy} esperado={c.raciones_esperadas} pct={c.avance_pct} semaforo={c.semaforo} />
                        </td>
                        <td className="p-3 text-right font-semibold text-slate-700">{fmtSoles(c.recaudacion_hoy)}</td>
                        <td className="p-3 text-slate-500">{c.ultima_atencion || '—'}</td>
                        <td className="p-3 text-center">
                          {(c.alertas || []).length > 0 ? (
                            <span className="px-2 py-0.5 rounded-full bg-red-100 text-red-700 text-xs font-bold">
                              {(c.alertas || []).length}
                            </span>
                          ) : (
                            <span className="text-slate-300">—</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="text-[11px] text-slate-400">
                Ordenado por criticidad: primero los comedores que requieren decisión hoy.
                Haga clic en un comedor o use el selector superior para ver su día.
              </p>
            </div>
          )}

          {/* ===== NIVEL COMEDOR ===== */}
          {nivel === 'comedor' && kpis && (
            <div className="space-y-4">
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                <TarjetaKPI titulo="Raciones hoy" valor={kpis.raciones_hoy} />
                <TarjetaKPI titulo="Esperadas (plan)" valor={kpis.raciones_esperadas ?? '—'} sub={datos.plan_del_dia ? `semana ${datos.plan_del_dia.semana}` : 'sin plan vigente'} />
                <TarjetaKPI titulo="Recaudación" valor={fmtSoles(kpis.recaudacion_hoy)} />
                <TarjetaKPI titulo="Tarifa promedio pagante" valor={kpis.tarifa_promedio_pagantes != null ? fmtSoles(kpis.tarifa_promedio_pagantes) : '—'} sub="afiliado + normal" />
              </div>

              <div className="bg-white border border-slate-200 rounded-xl p-4">
                <div className="flex items-center justify-between mb-2">
                  <p className="text-sm font-bold text-slate-700">Avance del día contra el menú planificado</p>
                  <ChipSemaforo semaforo={kpis.semaforo} estado={kpis.estado} />
                </div>
                <BarraAvance real={kpis.raciones_hoy} esperado={kpis.raciones_esperadas} pct={kpis.avance_pct} semaforo={kpis.semaforo} grande />
                {kpis.ultima_atencion && (
                  <p className="text-[11px] text-slate-400 mt-1">Última atención registrada: {kpis.ultima_atencion}</p>
                )}
              </div>

              <div className="bg-white border border-slate-200 rounded-xl p-4">
                <p className="text-sm font-bold text-slate-700 flex items-center gap-2 mb-2">
                  <Utensils size={15} className="text-emerald-600" /> Menú planificado del día
                </p>
                {datos.plan_del_dia ? (
                  <div className="text-sm text-slate-600 space-y-1">
                    <p className="font-semibold text-slate-800">{datos.plan_del_dia.receta}</p>
                    <p className="text-xs text-slate-500">
                      {datos.plan_del_dia.dia_nombre} · semana {datos.plan_del_dia.semana} ·
                      recolección proyectada {fmtSoles(datos.plan_del_dia.recoleccion_proyectada)}
                    </p>
                    <p className="text-xs text-slate-500">
                      Comensales del plan: {datos.plan_del_dia.comensales_social} sociales ·
                      {' '}{datos.plan_del_dia.comensales_afiliado} afiliados ·
                      {' '}{datos.plan_del_dia.comensales_normal} normales ·
                      {' '}{datos.plan_del_dia.comensales_cocinera} cocineras
                    </p>
                  </div>
                ) : (
                  <p className="text-xs text-slate-400 italic">
                    Este comedor no tiene planificación vigente para la fecha consultada.
                  </p>
                )}
              </div>

              <div className="bg-white border border-slate-200 rounded-xl p-4">
                <p className="text-sm font-bold text-slate-700 mb-2">Alertas y acciones sugeridas</p>
                {(datos.alertas || []).length === 0 ? (
                  <p className="text-sm text-emerald-700 flex items-center gap-2">
                    <CheckCircle size={16} /> Sin alertas: el comedor opera con normalidad.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {datos.alertas.map((a, i) => (
                      <div key={i} className="flex items-start gap-2 p-3 bg-amber-50 border border-amber-200 rounded-lg">
                        <AlertTriangle size={16} className="text-amber-600 shrink-0 mt-0.5" />
                        <div>
                          <p className="text-sm font-semibold text-slate-800">{a.texto}</p>
                          <p className="text-xs text-slate-500 mt-0.5">Acción sugerida: {a.accion}</p>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                <div className="bg-white border border-slate-200 rounded-xl p-4">
                  <p className="text-sm font-bold text-slate-700 mb-2">Atenciones de hoy por tipo</p>
                  <table className="w-full text-sm">
                    <tbody className="divide-y divide-slate-100">
                      {Object.entries(datos.desglose_tipos || {}).map(([t, v]) => (
                        <tr key={t}>
                          <td className="py-2 font-semibold text-slate-700">{t}</td>
                          <td className="py-2 text-right text-slate-800 font-bold">{v.raciones}</td>
                          <td className="py-2 text-right text-slate-500">{fmtSoles(v.recaudacion)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="bg-white border border-slate-200 rounded-xl p-4">
                  <p className="text-sm font-bold text-slate-700 mb-2">Últimas atenciones registradas</p>
                  {(datos.ultimas_atenciones || []).length === 0 ? (
                    <p className="text-xs text-slate-400 italic">Sin registros en la fecha consultada.</p>
                  ) : (
                    <table className="w-full text-sm">
                      <thead>
                        <tr className="text-slate-500 text-xs">
                          <th className="py-1 text-left font-semibold">Hora</th>
                          <th className="py-1 text-left font-semibold">Tipo</th>
                          <th className="py-1 text-right font-semibold">Raciones</th>
                          <th className="py-1 text-right font-semibold">Monto</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {datos.ultimas_atenciones.map((u, i) => (
                          <tr key={i}>
                            <td className="py-1.5 text-slate-600">{u.hora}</td>
                            <td className="py-1.5 text-slate-700">{u.tipo}</td>
                            <td className="py-1.5 text-right font-semibold text-slate-800">{u.raciones}</td>
                            <td className="py-1.5 text-right text-slate-500">{fmtSoles(u.monto)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
};