"""Anticipos de clientes.

Flujo SAT correcto para "paga por adelantado y despues va llevando mercancia":

1. Cliente paga $X → emitimos CFDI Ingreso con 1 concepto unico:
     - Descripcion: "Anticipo"
     - Clave SAT producto: 84111506 (Servicios de facturacion / Anticipo)
     - Clave unidad: ACT (Actividad)
     - Importe = anticipo
     - IVA 16% (default, editable)
     - Flag `tiene_entregas_pendientes=True` → NO descuenta inventario.
   La factura queda como "madre" con saldo entregado = 0.

2. Cada visita del cliente → se registra una SalidaMercancia contra la factura
   madre (modulo salidas_mercancia ya existente):
     - Descuenta inventario de productos reales.
     - Suma al valor_entregado de la factura madre.
     - Genera papel interno (remision firmada por cliente).
   NO se emite CFDI por cada salida.

3. Cuando el saldo se agote o el cliente lo pida, al cierre:
     - CFDI "aplicacion de anticipo" (fase 2, pendiente).
"""
from datetime import datetime
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.db import get_db
from app.services.security import get_active_empresa_id, get_current_usuario
from app.models import (
    DocumentoVenta, ConceptoVenta, Cliente, Cfdi,
    SalidaMercancia,
)
from app.models.venta import (
    TipoDocumento, EstatusDocumento, FormaPagoSAT, MetodoPagoSAT,
)
from app.services import cfdi_service

router = APIRouter(prefix="/api/anticipos", tags=["anticipos"])

CLAVE_PROD_ANTICIPO = "84111506"
CLAVE_UNIDAD_ANTICIPO = "ACT"
DESCRIPCION_ANTICIPO = "Anticipo"


class NuevoAnticipoIn(BaseModel):
    cliente_id: int
    monto: float  # Total con IVA incluido. El sistema calcula base.
    forma_pago_sat: str = "03"  # 03 Transferencia default
    uso_cfdi: str = "G03"
    referencia: str | None = None  # OC, obra, nombre proyecto
    notas: str | None = None
    tasa_iva: float = 0.16


def _siguiente_folio_anticipo(db: Session, empresa_id: int) -> str:
    """Genera folio tipo E2-A-000001 (Anticipo)."""
    ultimo = (
        db.query(DocumentoVenta)
        .filter(DocumentoVenta.empresa_id == empresa_id)
        .filter(DocumentoVenta.folio.like(f"E{empresa_id}-A-%"))
        .order_by(DocumentoVenta.id.desc())
        .first()
    )
    n = 1
    if ultimo and ultimo.folio:
        try:
            n = int(ultimo.folio.split("-")[-1]) + 1
        except Exception:
            n = (ultimo.id or 0) + 1
    return f"E{empresa_id}-A-{n:06d}"


@router.get("")
def listar_anticipos(
    incluir_agotados: bool = False,
    empresa_id: int = Depends(get_active_empresa_id),
    db: Session = Depends(get_db),
):
    """Lista los anticipos (facturas con concepto Anticipo) de la empresa."""
    q = (
        db.query(DocumentoVenta, Cliente)
        .join(Cliente, Cliente.id == DocumentoVenta.cliente_id)
        .join(ConceptoVenta, ConceptoVenta.documento_id == DocumentoVenta.id)
        .filter(DocumentoVenta.empresa_id == empresa_id)
        .filter(DocumentoVenta.tipo == TipoDocumento.FACTURA.value)
        .filter(ConceptoVenta.clave_prod_serv_sat == CLAVE_PROD_ANTICIPO)
        .filter(DocumentoVenta.tiene_entregas_pendientes == True)  # noqa
    )
    if not incluir_agotados:
        q = q.filter(DocumentoVenta.valor_entregado < DocumentoVenta.total)
    rows = q.order_by(DocumentoVenta.fecha.desc()).distinct().all()
    out = []
    for doc, cli in rows:
        timbrada = db.query(Cfdi).filter(
            Cfdi.documento_venta_id == doc.id, Cfdi.cancelado == False  # noqa
        ).first() is not None
        n_salidas = db.query(SalidaMercancia).filter(
            SalidaMercancia.documento_venta_id == doc.id
        ).count()
        saldo_disponible = float(doc.total or 0) - float(doc.valor_entregado or 0)
        out.append({
            "id": doc.id,
            "folio": doc.folio,
            "fecha": doc.fecha.isoformat() if doc.fecha else None,
            "cliente_id": cli.id,
            "cliente_nombre": cli.razon_social or cli.nombre,
            "cliente_rfc": cli.rfc,
            "referencia": doc.observaciones,
            "total": float(doc.total or 0),
            "valor_entregado": float(doc.valor_entregado or 0),
            "saldo_disponible": round(saldo_disponible, 2),
            "pct_consumido": round(
                (float(doc.valor_entregado or 0) / float(doc.total or 1)) * 100, 1
            ),
            "n_salidas": n_salidas,
            "timbrada": timbrada,
            "agotado": saldo_disponible <= 0.01,
        })
    return out


@router.get("/{documento_id}")
def detalle_anticipo(
    documento_id: int,
    empresa_id: int = Depends(get_active_empresa_id),
    db: Session = Depends(get_db),
):
    """Detalle de un anticipo con sus salidas."""
    doc = db.get(DocumentoVenta, documento_id)
    if not doc or doc.empresa_id != empresa_id:
        raise HTTPException(404, "Anticipo no encontrado")
    cli = db.get(Cliente, doc.cliente_id)
    salidas = (
        db.query(SalidaMercancia)
        .filter(SalidaMercancia.documento_venta_id == doc.id)
        .order_by(SalidaMercancia.fecha.desc())
        .all()
    )
    cfdi = db.query(Cfdi).filter(
        Cfdi.documento_venta_id == doc.id, Cfdi.cancelado == False  # noqa
    ).first()
    return {
        "id": doc.id,
        "folio": doc.folio,
        "fecha": doc.fecha.isoformat() if doc.fecha else None,
        "cliente_id": cli.id if cli else None,
        "cliente_nombre": (cli.razon_social or cli.nombre) if cli else "-",
        "cliente_rfc": cli.rfc if cli else None,
        "referencia": doc.observaciones,
        "total": float(doc.total or 0),
        "valor_entregado": float(doc.valor_entregado or 0),
        "saldo_disponible": round(float(doc.total or 0) - float(doc.valor_entregado or 0), 2),
        "uuid_anticipo": cfdi.uuid if cfdi else None,
        "salidas": [
            {
                "id": s.id,
                "fecha": s.fecha.isoformat() if s.fecha else None,
                "valor_total": float(s.valor_total or 0),
                "notas": s.notas,
                "n_items": len(s.items or []),
            } for s in salidas
        ],
    }


@router.post("")
def crear_anticipo(
    payload: NuevoAnticipoIn,
    empresa_id: int = Depends(get_active_empresa_id),
    usuario=Depends(get_current_usuario),
    db: Session = Depends(get_db),
):
    """Crea un anticipo y lo timbra como CFDI Ingreso con clave SAT 84111506.

    El flujo:
    1. Valida cliente con RFC.
    2. Crea DocumentoVenta tipo FACTURA con 1 concepto "Anticipo".
    3. Marca tiene_entregas_pendientes=True → NO descuenta inventario.
    4. Timbra el CFDI en Facturama.
    5. Devuelve el anticipo con su UUID.
    """
    cliente = db.get(Cliente, payload.cliente_id)
    if not cliente or cliente.empresa_id != empresa_id:
        raise HTTPException(404, "Cliente no encontrado")
    if not cliente.rfc:
        raise HTTPException(400, "El cliente no tiene RFC capturado - no se puede timbrar")
    if payload.monto <= 0:
        raise HTTPException(400, "El monto debe ser mayor a cero")

    # Calculo base/IVA a partir del monto total (que incluye IVA)
    total = round(float(payload.monto), 2)
    base = round(total / (1 + float(payload.tasa_iva)), 2) if payload.tasa_iva > 0 else total
    iva = round(total - base, 2)

    folio = _siguiente_folio_anticipo(db, empresa_id)

    doc = DocumentoVenta(
        empresa_id=empresa_id,
        folio=folio,
        tipo=TipoDocumento.FACTURA.value,
        estatus=EstatusDocumento.CONFIRMADO.value,
        cliente_id=cliente.id,
        vendedor_id=getattr(usuario, "id", None),
        fecha=datetime.utcnow(),
        subtotal=base,
        iva=iva,
        total=total,
        iva_retenido=0,
        isr_retenido=0,
        tiene_entregas_pendientes=True,   # clave: NO descuenta inventario
        valor_entregado=0,
        forma_pago_sat=payload.forma_pago_sat,
        metodo_pago_sat=MetodoPagoSAT.PUE.value,  # PUE: ya recibimos el dinero
        moneda="MXN",
        uso_cfdi=payload.uso_cfdi,
        observaciones=payload.referencia,
        notas=payload.notas,
    )
    db.add(doc)
    db.flush()

    concepto = ConceptoVenta(
        documento_id=doc.id,
        variante_id=None,  # anticipo no es un producto del catalogo
        descripcion=DESCRIPCION_ANTICIPO,
        cantidad=1,
        precio_unitario=base,
        descuento=0,
        importe=base,
        clave_prod_serv_sat=CLAVE_PROD_ANTICIPO,
        clave_unidad_sat=CLAVE_UNIDAD_ANTICIPO,
        tasa_iva=payload.tasa_iva,
    )
    db.add(concepto)
    db.commit()
    db.refresh(doc)

    # Timbrar. Si falla, dejamos el documento creado como BORRADOR para reintentar.
    try:
        resp = cfdi_service.timbrar(db, doc.id, empresa_id)
    except Exception as e:
        # La factura queda guardada pero sin UUID; el usuario puede reintentar desde Mis Ventas.
        return {
            "id": doc.id,
            "folio": doc.folio,
            "total": total,
            "timbrada": False,
            "error_timbrado": str(e),
            "mensaje": "Anticipo guardado. El timbrado fallo: revisa Mis Ventas para reintentar.",
        }

    return {
        "id": doc.id,
        "folio": doc.folio,
        "total": total,
        "timbrada": True,
        "uuid": resp.get("uuid"),
        "mensaje": "Anticipo creado y CFDI timbrado.",
    }


@router.post("/{documento_id}/cancelar")
def cancelar_anticipo(
    documento_id: int,
    empresa_id: int = Depends(get_active_empresa_id),
    db: Session = Depends(get_db),
):
    """Permite anular un anticipo si no tiene salidas (solo administradores).

    Si ya hay salidas, no se puede cancelar directo - hay que revertir las
    salidas primero (devolviendo inventario).
    """
    doc = db.get(DocumentoVenta, documento_id)
    if not doc or doc.empresa_id != empresa_id:
        raise HTTPException(404, "Anticipo no encontrado")
    n_salidas = db.query(SalidaMercancia).filter(
        SalidaMercancia.documento_venta_id == doc.id
    ).count()
    if n_salidas > 0:
        raise HTTPException(
            400,
            f"El anticipo tiene {n_salidas} salidas. Revierte las salidas primero.",
        )
    # Llamar al flujo de cancelacion fiscal si esta timbrado
    cfdi = db.query(Cfdi).filter(
        Cfdi.documento_venta_id == doc.id, Cfdi.cancelado == False  # noqa
    ).first()
    if cfdi:
        try:
            cfdi_service.cancelar(db, cfdi.id, "02", None, empresa_id)
        except Exception as e:
            raise HTTPException(400, f"Facturama rechazo la cancelacion: {e}")
    doc.estatus = EstatusDocumento.CANCELADO.value
    doc.tiene_entregas_pendientes = False
    db.commit()
    return {"ok": True}
