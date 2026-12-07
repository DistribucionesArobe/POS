import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import Layout from "../components/Layout";
import { api } from "../api/client";

type Anticipo = {
  id: number;
  folio: string;
  fecha: string | null;
  cliente_id: number;
  cliente_nombre: string;
  cliente_rfc: string | null;
  referencia: string | null;
  total: number;
  valor_entregado: number;
  saldo_disponible: number;
  pct_consumido: number;
  n_salidas: number;
  timbrada: boolean;
  agotado: boolean;
};

type ClienteOpt = { id: number; nombre: string; rfc: string | null };

const fmt = (n: number) =>
  "$" + (n || 0).toLocaleString("es-MX", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fmtDate = (s: string | null) =>
  s ? new Date(s).toLocaleDateString("es-MX", { day: "2-digit", month: "short", year: "2-digit" }) : "-";

export default function Anticipos() {
  const [lista, setLista] = useState<Anticipo[]>([]);
  const [loading, setLoading] = useState(true);
  const [incluirAgotados, setIncluirAgotados] = useState(false);
  const [busqueda, setBusqueda] = useState("");
  const [mostrarNuevo, setMostrarNuevo] = useState(false);

  async function cargar() {
    setLoading(true);
    try {
      const r = await api.get("/api/anticipos", { params: { incluir_agotados: incluirAgotados } });
      setLista(r.data || []);
    } catch { setLista([]); }
    finally { setLoading(false); }
  }
  useEffect(() => { cargar(); }, [incluirAgotados]);

  const filtradas = useMemo(() => {
    if (!busqueda.trim()) return lista;
    const q = busqueda.toLowerCase();
    return lista.filter(a =>
      a.folio.toLowerCase().includes(q) ||
      a.cliente_nombre.toLowerCase().includes(q) ||
      (a.cliente_rfc || "").toLowerCase().includes(q) ||
      (a.referencia || "").toLowerCase().includes(q)
    );
  }, [lista, busqueda]);

  const resumen = useMemo(() => {
    const total = filtradas.reduce((s, a) => s + a.total, 0);
    const consumido = filtradas.reduce((s, a) => s + a.valor_entregado, 0);
    const disponible = filtradas.reduce((s, a) => s + a.saldo_disponible, 0);
    return { total, consumido, disponible };
  }, [filtradas]);

  return (
    <Layout title="💰 Anticipos" subtitle="Clientes que pagaron por adelantado y van retirando mercancía"
      actions={
        <button onClick={() => setMostrarNuevo(true)}
          style={{ background: "#0d9488", color: "white", border: 0,
            padding: "10px 18px", borderRadius: 6, fontSize: 14, fontWeight: 700, cursor: "pointer" }}>
          + Nuevo anticipo
        </button>
      }>

      {/* Filtros */}
      <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 12, flexWrap: "wrap" }}>
        <input placeholder="Buscar folio, cliente, RFC o referencia..."
          value={busqueda} onChange={(e) => setBusqueda(e.target.value)}
          style={{ flex: 1, minWidth: 260, padding: "8px 12px", fontSize: 14,
            border: "1px solid #cbd5e1", borderRadius: 6 }} />
        <label style={{ fontSize: 13, display: "flex", alignItems: "center", gap: 6 }}>
          <input type="checkbox" checked={incluirAgotados}
            onChange={(e) => setIncluirAgotados(e.target.checked)} />
          Incluir agotados
        </label>
      </div>

      {/* Resumen */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 10, marginBottom: 14 }}>
        <MiniCard label="# Anticipos activos" valor={filtradas.length.toString()} />
        <MiniCard label="Total recibido" valor={fmt(resumen.total)} color="#0f172a" />
        <MiniCard label="Entregado" valor={fmt(resumen.consumido)} color="#059669" />
        <MiniCard label="Saldo disponible" valor={fmt(resumen.disponible)} color="#0d9488" />
      </div>

      {loading ? (
        <div className="card" style={{ padding: 40, textAlign: "center" }}>Cargando…</div>
      ) : filtradas.length === 0 ? (
        <div className="card" style={{ padding: 40, textAlign: "center" }}>
          <div style={{ fontSize: 48, marginBottom: 8 }}>💰</div>
          <h3 style={{ margin: 0 }}>Sin anticipos activos</h3>
          <p style={{ color: "#64748b" }}>
            Cuando un cliente pague por adelantado, click "+ Nuevo anticipo".
          </p>
        </div>
      ) : (
        <div className="card" style={{ padding: 0, overflow: "hidden" }}>
          <table style={{ width: "100%", borderCollapse: "collapse" }}>
            <thead>
              <tr style={{ background: "#f8fafc", borderBottom: "2px solid #e2e8f0", textAlign: "left" }}>
                <th style={th}>Folio</th>
                <th style={th}>Fecha</th>
                <th style={th}>Cliente</th>
                <th style={th}>Referencia</th>
                <th style={{ ...th, textAlign: "right" }}>Total</th>
                <th style={{ ...th, textAlign: "right" }}>Entregado</th>
                <th style={{ ...th, textAlign: "right" }}>Disponible</th>
                <th style={{ ...th, textAlign: "center" }}>Consumo</th>
                <th style={{ ...th, textAlign: "center" }}></th>
              </tr>
            </thead>
            <tbody>
              {filtradas.map((a) => (
                <tr key={a.id} style={{ borderBottom: "1px solid #f1f5f9" }}>
                  <td style={td}><strong>{a.folio}</strong>{!a.timbrada && (
                    <span style={{ marginLeft: 6, fontSize: 10, padding: "2px 6px",
                      background: "#fef3c7", color: "#92400e", borderRadius: 3, fontWeight: 700 }}>
                      sin timbrar
                    </span>
                  )}</td>
                  <td style={td}>{fmtDate(a.fecha)}</td>
                  <td style={td}>
                    <div>{a.cliente_nombre}</div>
                    <div style={{ fontSize: 11, color: "#64748b" }}>{a.cliente_rfc}</div>
                  </td>
                  <td style={{ ...td, fontSize: 12, color: "#475569" }}>{a.referencia || "—"}</td>
                  <td style={{ ...td, textAlign: "right", fontWeight: 700 }}>{fmt(a.total)}</td>
                  <td style={{ ...td, textAlign: "right", color: "#059669" }}>{fmt(a.valor_entregado)}</td>
                  <td style={{ ...td, textAlign: "right", fontWeight: 700,
                    color: a.saldo_disponible <= 0 ? "#64748b" : "#0d9488" }}>
                    {fmt(a.saldo_disponible)}
                  </td>
                  <td style={{ ...td, textAlign: "center", minWidth: 120 }}>
                    <div style={{ background: "#e2e8f0", borderRadius: 10, height: 6, overflow: "hidden" }}>
                      <div style={{
                        width: `${Math.min(a.pct_consumido, 100)}%`,
                        height: "100%",
                        background: a.pct_consumido >= 100 ? "#dc2626" :
                                     a.pct_consumido >= 80 ? "#f59e0b" : "#0d9488",
                      }} />
                    </div>
                    <div style={{ fontSize: 10, color: "#64748b", marginTop: 3 }}>
                      {a.pct_consumido.toFixed(0)}% · {a.n_salidas} salida{a.n_salidas !== 1 ? "s" : ""}
                    </div>
                  </td>
                  <td style={{ ...td, textAlign: "center" }}>
                    <Link to={`/entregas-pendientes?doc=${a.id}`}
                      style={{ background: "#0d9488", color: "white", padding: "6px 12px",
                        borderRadius: 4, fontSize: 12, fontWeight: 700,
                        textDecoration: "none", display: "inline-block" }}>
                      📦 Salidas
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {mostrarNuevo && (
        <NuevoAnticipoModal
          onClose={() => setMostrarNuevo(false)}
          onSaved={() => { setMostrarNuevo(false); cargar(); }}
        />
      )}
    </Layout>
  );
}

const th: React.CSSProperties = { padding: "10px 12px", fontSize: 11, fontWeight: 700,
  color: "#334155", textTransform: "uppercase", letterSpacing: 0.5 };
const td: React.CSSProperties = { padding: "10px 12px", fontSize: 13 };

function MiniCard({ label, valor, color }: { label: string; valor: string; color?: string }) {
  return (
    <div style={{ background: "white", padding: 14, borderRadius: 8, border: "1px solid #e2e8f0" }}>
      <div style={{ fontSize: 11, color: "#64748b", textTransform: "uppercase",
        letterSpacing: 0.5, fontWeight: 600 }}>{label}</div>
      <div style={{ fontSize: 20, fontWeight: 800, marginTop: 4, color: color || "#0f172a" }}>{valor}</div>
    </div>
  );
}

function NuevoAnticipoModal({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [clientes, setClientes] = useState<ClienteOpt[]>([]);
  const [clienteId, setClienteId] = useState<number | null>(null);
  const [buscaCliente, setBuscaCliente] = useState("");
  const [monto, setMonto] = useState<string>("");
  const [formaPago, setFormaPago] = useState("03");
  const [usoCfdi, setUsoCfdi] = useState("G03");
  const [referencia, setReferencia] = useState("");
  const [tasaIva, setTasaIva] = useState("0.16");
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api.get("/api/clientes").then(r => setClientes(r.data || []));
  }, []);

  const clientesFiltrados = useMemo(() => {
    if (!buscaCliente.trim()) return clientes.slice(0, 50);
    const q = buscaCliente.toLowerCase();
    return clientes.filter(c =>
      c.nombre.toLowerCase().includes(q) ||
      (c.rfc || "").toLowerCase().includes(q)
    ).slice(0, 50);
  }, [clientes, buscaCliente]);

  async function guardar() {
    if (!clienteId) { setErr("Selecciona un cliente"); return; }
    const m = parseFloat(monto);
    if (isNaN(m) || m <= 0) { setErr("Monto invalido"); return; }
    setLoading(true); setErr(null);
    try {
      const r = await api.post("/api/anticipos", {
        cliente_id: clienteId,
        monto: m,
        forma_pago_sat: formaPago,
        uso_cfdi: usoCfdi,
        referencia: referencia || null,
        tasa_iva: parseFloat(tasaIva),
      });
      if (r.data.timbrada) {
        alert(`✅ ${r.data.mensaje}\nFolio: ${r.data.folio}\nUUID: ${r.data.uuid}`);
      } else {
        alert(`⚠ ${r.data.mensaje}\nFolio: ${r.data.folio}\nError: ${r.data.error_timbrado || ""}`);
      }
      onSaved();
    } catch (e: any) {
      setErr(e.response?.data?.detail || e.message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.5)",
      display: "flex", alignItems: "flex-start", justifyContent: "center",
      zIndex: 1000, padding: 20, overflow: "auto",
    }} onClick={onClose}>
      <div onClick={(e) => e.stopPropagation()}
        style={{ background: "white", borderRadius: 10, padding: 24, width: "100%",
          maxWidth: 600, boxShadow: "0 20px 50px rgba(0,0,0,0.3)" }}>
        <h2 style={{ margin: "0 0 4px 0" }}>Nuevo anticipo</h2>
        <p style={{ margin: "0 0 20px 0", fontSize: 13, color: "#64748b" }}>
          Se emitirá un CFDI con 1 concepto "Anticipo" (clave 84111506).
          El inventario NO se descontará hasta que registres salidas.
        </p>

        <label style={lbl}>Cliente</label>
        <input placeholder="Buscar por nombre o RFC..."
          value={buscaCliente} onChange={(e) => setBuscaCliente(e.target.value)}
          style={inp} />
        <div style={{ maxHeight: 180, overflow: "auto", border: "1px solid #e2e8f0",
          borderRadius: 6, marginBottom: 12 }}>
          {clientesFiltrados.map(c => (
            <div key={c.id}
              onClick={() => { setClienteId(c.id); setBuscaCliente(c.nombre); }}
              style={{
                padding: "8px 12px", cursor: "pointer",
                background: clienteId === c.id ? "#ecfdf5" : "white",
                borderBottom: "1px solid #f1f5f9", fontSize: 13,
              }}>
              <strong>{c.nombre}</strong>
              <span style={{ marginLeft: 8, color: "#64748b", fontSize: 11 }}>{c.rfc}</span>
            </div>
          ))}
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
          <div>
            <label style={lbl}>Monto total (con IVA)</label>
            <input type="number" step="0.01" value={monto} autoFocus
              onChange={(e) => setMonto(e.target.value)} style={inp} placeholder="80000.00" />
          </div>
          <div>
            <label style={lbl}>Tasa IVA</label>
            <select value={tasaIva} onChange={(e) => setTasaIva(e.target.value)} style={inp}>
              <option value="0.16">16% general</option>
              <option value="0.08">8% frontera</option>
              <option value="0">0% exento</option>
            </select>
          </div>
          <div>
            <label style={lbl}>Forma de pago SAT</label>
            <select value={formaPago} onChange={(e) => setFormaPago(e.target.value)} style={inp}>
              <option value="03">03 - Transferencia</option>
              <option value="01">01 - Efectivo</option>
              <option value="02">02 - Cheque nominativo</option>
              <option value="04">04 - Tarjeta de crédito</option>
              <option value="28">28 - Tarjeta de débito</option>
            </select>
          </div>
          <div>
            <label style={lbl}>Uso CFDI</label>
            <select value={usoCfdi} onChange={(e) => setUsoCfdi(e.target.value)} style={inp}>
              <option value="G03">G03 - Gastos en general</option>
              <option value="G01">G01 - Adquisición mercancías</option>
              <option value="S01">S01 - Sin efectos fiscales</option>
            </select>
          </div>
        </div>

        <label style={lbl}>Referencia / OC / Obra (opcional)</label>
        <input value={referencia} onChange={(e) => setReferencia(e.target.value)}
          style={inp} placeholder="Ej. OC-1234, Obra Juárez, etc." />

        {err && <div style={{ color: "#dc2626", fontSize: 13, marginTop: 10 }}>⚠ {err}</div>}

        <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", marginTop: 16 }}>
          <button onClick={onClose} disabled={loading}
            style={{ padding: "10px 18px", background: "white", color: "#334155",
              border: "1px solid #cbd5e1", borderRadius: 6, cursor: "pointer", fontWeight: 600 }}>
            Cancelar
          </button>
          <button onClick={guardar} disabled={loading}
            style={{ padding: "10px 20px", background: "#0d9488", color: "white",
              border: 0, borderRadius: 6, cursor: "pointer", fontWeight: 700 }}>
            {loading ? "Timbrando…" : "✓ Crear y timbrar"}
          </button>
        </div>
      </div>
    </div>
  );
}

const lbl: React.CSSProperties = { display: "block", fontSize: 12, fontWeight: 700,
  color: "#475569", marginBottom: 4, marginTop: 8 };
const inp: React.CSSProperties = { width: "100%", padding: "8px 10px",
  border: "1px solid #cbd5e1", borderRadius: 6, fontSize: 14, marginBottom: 4 };
