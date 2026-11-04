"""Logica de timbrado/cancelacion via Facturama, por empresa."""
from datetime import datetime
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.integrations.facturama import FacturamaClient, FacturamaError
from app.models import (
    DocumentoVenta, Cfdi, Cliente, Empresa,
    CuentaPorCobrar, AbonoCxC, ComplementoPago,
)
from app.services import email_service

IVA_TASA = 0.16

# Codigos SAT que aplican a CFDI tipo P (Pago)
SAT_CLAVE_PROD_PAGO = "84111506"  # Servicios de facturación
SAT_CLAVE_UNIDAD_PAGO = "ACT"      # Actividad


def _parsear_correos_adicionales(correos_str: str | None) -> list[str]:
    """Convierte 'a@x.com,b@y.com, c@z.com' -> ['a@x.com', 'b@y.com', 'c@z.com'].
    Permite separador coma, punto y coma, espacio o salto de linea."""
    if not correos_str:
        return []
    import re
    partes = re.split(r"[,;\s]+", correos_str)
    return [p.strip() for p in partes if p and "@" in p]


def timbrar(db: Session, documento_id: int, empresa_id: int) -> dict:
    doc = db.get(DocumentoVenta, documento_id)
    if not doc:
        raise ValueError("Documento no existe")
    if doc.empresa_id != empresa_id:
        raise ValueError("El documento es de otra empresa")
    if doc.tipo != "FACTURA":
        raise ValueError("Solo se timbran documentos tipo FACTURA")

    cliente = db.get(Cliente, doc.cliente_id)
    if not cliente or not cliente.rfc:
        raise ValueError("Cliente sin RFC - no se puede timbrar")

    empresa = db.get(Empresa, empresa_id)
    if not empresa:
        raise ValueError("Empresa no existe")

    existente = db.query(Cfdi).filter(Cfdi.documento_venta_id == doc.id).first()
    if existente and not existente.cancelado:
        raise ValueError(f"Documento ya timbrado (UUID {existente.uuid})")

    client = FacturamaClient(empresa)
    try:
        response = client.emitir_ingreso(documento=doc, cliente=cliente)
    except FacturamaError as e:
        raise ValueError(f"Facturama rechazo el timbrado: {e}")

    uuid = response["Complement"]["TaxStamp"]["Uuid"]
    facturama_id = response.get("Id")
    fecha_str = response["Complement"]["TaxStamp"]["Date"].replace("Z", "")

    cfdi = Cfdi(
        documento_venta_id=doc.id,
        uuid=uuid,
        serie=response.get("Serie", ""),
        folio=str(response.get("Folio", "")),
        fecha_timbrado=datetime.fromisoformat(fecha_str.split("+")[0]),
        rfc_emisor=response["Issuer"]["Rfc"],
        rfc_receptor=response["Receiver"]["Rfc"],
        total=doc.total,
        tipo_comprobante="I",
        respuesta_pac=response,
        xml_url=f"facturama://{facturama_id}/xml" if facturama_id else None,
        pdf_url=f"facturama://{facturama_id}/pdf" if facturama_id else None,
    )

    db.add(cfdi)
    db.commit()
    db.refresh(cfdi)

    # Seed de CxC si la factura es PPD y por algun motivo no se creo en el alta
    # (p.ej. venta convertida de PUE a PPD, duplicado sin re-crear CxC, bug historico).
    # Idempotente: si ya existe, no hace nada.
    if doc.metodo_pago_sat == "PPD":
        existe_cxc = db.query(CuentaPorCobrar).filter(
            CuentaPorCobrar.documento_id == doc.id
        ).first()
        if not existe_cxc:
            try:
                db.add(CuentaPorCobrar(
                    cliente_id=doc.cliente_id,
                    documento_id=doc.id,
                    monto_original=doc.total,
                    saldo=doc.total,
                    fecha_emision=doc.fecha or datetime.utcnow(),
                    pagado=False,
                ))
                db.commit()
            except Exception:
                db.rollback()  # no bloqueamos el timbrado por esto

    # Envio automatico via SMTP propio (descarga XML, genera PDF propio y los adjunta)
    if facturama_id and cliente.correo and email_service.smtp_configurado():
        try:
            xml_bytes = client.descargar_xml(facturama_id)
            # PDF propio con el formato del sistema (footer correcto, etc.)
            try:
                from app.services import cfdi_pdf_service
                pdf_bytes = cfdi_pdf_service.generar_pdf_cfdi(db, cfdi.id, empresa_id, xml_bytes)
            except Exception:
                # Fallback al PDF de Facturama si nuestro motor falla
                pdf_bytes = client.descargar_pdf(facturama_id)
            cc_list = _parsear_correos_adicionales(getattr(cliente, "correos_adicionales", None))
            ok, err = email_service.enviar_cfdi(
                destinatario=cliente.correo,
                nombre_destinatario=cliente.razon_social or cliente.nombre,
                uuid=cfdi.uuid,
                serie=cfdi.serie,
                folio=cfdi.folio,
                rfc_emisor=empresa.rfc,
                razon_social_emisor=empresa.razon_social or empresa.nombre,
                xml_bytes=xml_bytes,
                pdf_bytes=pdf_bytes,
                cc=cc_list,
            )
            if ok:
                cfdi.correo_enviado_a = cliente.correo
                cfdi.correo_enviado_en = datetime.utcnow()
                db.commit()
        except Exception:
            pass  # no rompemos el timbrado por fallo de mail

    return {
        "cfdi_id": cfdi.id, "uuid": cfdi.uuid, "serie": cfdi.serie, "folio": cfdi.folio,
        "rfc_emisor": cfdi.rfc_emisor, "rfc_receptor": cfdi.rfc_receptor,
        "total": float(cfdi.total),
        "correo_enviado_a": cfdi.correo_enviado_a,
    }


def cancelar(db: Session, cfdi_id: int, motivo: str, uuid_sustituye: str | None, empresa_id: int):
    cfdi = db.get(Cfdi, cfdi_id)
    if not cfdi:
        raise ValueError("CFDI no existe")
    doc = db.get(DocumentoVenta, cfdi.documento_venta_id)
    if not doc or doc.empresa_id != empresa_id:
        raise ValueError("CFDI de otra empresa")
    empresa = db.get(Empresa, empresa_id)

    facturama_id = (cfdi.xml_url or "").replace("facturama://", "").split("/")[0]
    if not facturama_id:
        raise ValueError("No se conoce el ID Facturama del CFDI")
    try:
        FacturamaClient(empresa).cancelar(facturama_id, motivo, uuid_sustituye)
    except FacturamaError as e:
        raise ValueError(f"Facturama rechazo cancelacion: {e}")
    cfdi.cancelado = True
    cfdi.motivo_cancelacion = motivo
    cfdi.uuid_sustituye = uuid_sustituye
    cfdi.fecha_cancelacion = datetime.utcnow()
    db.commit()
    return {"ok": True, "uuid": cfdi.uuid, "motivo": motivo}


def descargar_xml(db: Session, cfdi_id: int, empresa_id: int) -> bytes:
    cfdi = db.get(Cfdi, cfdi_id)
    if not cfdi:
        raise ValueError("CFDI no existe")
    doc = db.get(DocumentoVenta, cfdi.documento_venta_id)
    if not doc or doc.empresa_id != empresa_id:
        raise ValueError("CFDI de otra empresa")
    empresa = db.get(Empresa, empresa_id)
    facturama_id = (cfdi.xml_url or "").replace("facturama://", "").split("/")[0]
    return FacturamaClient(empresa).descargar_xml(facturama_id)


def emitir_nota_credito_cfdi(db: Session, nc_id: int, empresa_id: int) -> dict:
    """Emite CFDI Egreso (tipo E) para una NOTA_CREDITO ya creada."""
    nc = db.get(DocumentoVenta, nc_id)
    if not nc or nc.empresa_id != empresa_id:
        raise ValueError("Nota de credito no existe o de otra empresa")
    if nc.tipo != "NOTA_CREDITO":
        raise ValueError("Documento no es nota de credito")
    if not nc.factura_relacionada_id:
        raise ValueError("NC sin factura relacionada")

    factura = db.get(DocumentoVenta, nc.factura_relacionada_id)
    cfdi_factura = db.query(Cfdi).filter(Cfdi.documento_venta_id == factura.id).first()
    if not cfdi_factura:
        raise ValueError("La factura relacionada no esta timbrada - no se puede emitir NC fiscal")

    cliente = db.get(Cliente, nc.cliente_id)
    empresa = db.get(Empresa, empresa_id)

    existente = db.query(Cfdi).filter(Cfdi.documento_venta_id == nc.id).first()
    if existente and not existente.cancelado:
        raise ValueError(f"NC ya timbrada (UUID {existente.uuid})")

    client = FacturamaClient(empresa)

    # Construir payload Egreso con CfdiRelacionados al UUID original
    items = []
    for c in nc.conceptos:
        importe = float(c.importe)
        tasa = float(c.tasa_iva)
        iva_calc = round(importe * tasa, 2)
        items.append({
            "ProductCode": c.clave_prod_serv_sat or "01010101",
            "IdentificationNumber": str(c.variante_id),
            "Description": c.descripcion,
            "Unit": "Pieza",
            "UnitCode": c.clave_unidad_sat or "H87",
            "UnitPrice": float(c.precio_unitario),
            "Quantity": float(c.cantidad),
            "Subtotal": importe,
            "TaxObject": "02",
            "Taxes": [{
                "Total": iva_calc, "Name": "IVA", "Base": importe,
                "Rate": tasa, "IsRetention": False,
            }],
            "Total": importe + iva_calc,
        })

    payload = {
        "NameId": "2",
        "CfdiType": "E",
        "PaymentForm": nc.forma_pago_sat,
        "PaymentMethod": "PUE",
        "Currency": "MXN",
        "ExpeditionPlace": empresa.codigo_postal,
        "Issuer": {
            "FiscalRegime": empresa.regimen_fiscal,
            "Rfc": empresa.rfc,
            "Name": (empresa.razon_social or empresa.nombre).upper(),
        },
        "Receiver": {
            "Rfc": cliente.rfc,
            "Name": (cliente.razon_social or cliente.nombre).upper(),
            "FiscalRegime": cliente.regimen_fiscal or "616",
            "TaxZipCode": cliente.codigo_postal or empresa.codigo_postal,
            "CfdiUse": "G02",
        },
        "Relations": {
            "Type": "01",  # 01 = Nota de credito de los documentos relacionados
            "Cfdis": [{"Uuid": cfdi_factura.uuid}],
        },
        "Items": items,
    }
    try:
        response = client._post("/3/cfdis", payload)
    except FacturamaError as e:
        raise ValueError(f"Facturama rechazo NC: {e}")

    uuid = response["Complement"]["TaxStamp"]["Uuid"]
    facturama_id = response.get("Id")
    fecha_str = response["Complement"]["TaxStamp"]["Date"].replace("Z", "")

    cfdi_nc = Cfdi(
        documento_venta_id=nc.id,
        uuid=uuid,
        serie=response.get("Serie", ""),
        folio=str(response.get("Folio", "")),
        fecha_timbrado=datetime.fromisoformat(fecha_str.split("+")[0]),
        rfc_emisor=response["Issuer"]["Rfc"],
        rfc_receptor=response["Receiver"]["Rfc"],
        total=nc.total,
        tipo_comprobante="E",
        respuesta_pac=response,
        xml_url=f"facturama://{facturama_id}/xml" if facturama_id else None,
        pdf_url=f"facturama://{facturama_id}/pdf" if facturama_id else None,
    )

    db.add(cfdi_nc)
    db.commit()

    if facturama_id and cliente.correo and email_service.smtp_configurado():
        try:
            xml_bytes = client.descargar_xml(facturama_id)
            pdf_bytes = client.descargar_pdf(facturama_id)
            ok, _ = email_service.enviar_cfdi(
                destinatario=cliente.correo,
                nombre_destinatario=cliente.razon_social or cliente.nombre,
                uuid=cfdi_nc.uuid, serie=cfdi_nc.serie, folio=cfdi_nc.folio,
                rfc_emisor=empresa.rfc,
                razon_social_emisor=empresa.razon_social or empresa.nombre,
                xml_bytes=xml_bytes, pdf_bytes=pdf_bytes,
                cc=_parsear_correos_adicionales(getattr(cliente, "correos_adicionales", None)),
            )
            if ok:
                cfdi_nc.correo_enviado_a = cliente.correo
                cfdi_nc.correo_enviado_en = datetime.utcnow()
                db.commit()
        except Exception:
            pass

    return {
        "cfdi_id": cfdi_nc.id, "uuid": uuid,
        "serie": cfdi_nc.serie, "folio": cfdi_nc.folio,
        "correo_enviado_a": cfdi_nc.correo_enviado_a,
    }


def reenviar_correo(db: Session, cfdi_id: int, email: str | None, empresa_id: int) -> dict:
    """Re-envia un CFDI ya timbrado al correo dado (o al del cliente) via SMTP propio."""
    cfdi = db.get(Cfdi, cfdi_id)
    if not cfdi:
        raise ValueError("CFDI no existe")
    doc = db.get(DocumentoVenta, cfdi.documento_venta_id)
    if not doc or doc.empresa_id != empresa_id:
        raise ValueError("CFDI de otra empresa")
    cliente = db.get(Cliente, doc.cliente_id)
    destino = email or (cliente.correo if cliente else None)
    if not destino:
        raise ValueError("No hay correo en el cliente y no se especifico uno")

    if not email_service.smtp_configurado():
        raise ValueError(
            "SMTP no configurado. Define SMTP_HOST, SMTP_USER y SMTP_PASSWORD en el backend."
        )

    empresa = db.get(Empresa, empresa_id)
    facturama_id = (cfdi.xml_url or "").replace("facturama://", "").split("/")[0]
    if not facturama_id:
        raise ValueError("CFDI sin id Facturama")

    client = FacturamaClient(empresa)
    try:
        xml_bytes = client.descargar_xml(facturama_id)
        pdf_bytes = client.descargar_pdf(facturama_id)
    except Exception as e:
        raise ValueError(f"No se pudo bajar XML/PDF de Facturama: {e}")

    cc_list = _parsear_correos_adicionales(getattr(cliente, "correos_adicionales", None)) if cliente else []
    ok, err = email_service.enviar_cfdi(
        destinatario=destino,
        nombre_destinatario=(cliente.razon_social if cliente else "") or (cliente.nombre if cliente else ""),
        uuid=cfdi.uuid, serie=cfdi.serie, folio=cfdi.folio,
        rfc_emisor=empresa.rfc,
        razon_social_emisor=empresa.razon_social or empresa.nombre,
        xml_bytes=xml_bytes, pdf_bytes=pdf_bytes,
        cc=cc_list,
    )
    if not ok:
        raise ValueError(f"SMTP rechazo el envio: {err}")

    cfdi.correo_enviado_a = destino
    cfdi.correo_enviado_en = datetime.utcnow()
    db.commit()
    return {"ok": True, "correo_enviado_a": destino}


def descargar_pdf_cfdi(db: Session, cfdi_id: int, empresa_id: int) -> bytes:
    """Genera PDF de CFDI usando nuestro motor propio.
    Si algo falla cae al PDF de Facturama como fallback."""
    cfdi = db.get(Cfdi, cfdi_id)
    if not cfdi:
        raise ValueError("CFDI no existe")
    doc = db.get(DocumentoVenta, cfdi.documento_venta_id)
    if not doc or doc.empresa_id != empresa_id:
        raise ValueError("CFDI de otra empresa")
    empresa = db.get(Empresa, empresa_id)
    facturama_id = (cfdi.xml_url or "").replace("facturama://", "").split("/")[0]
    client = FacturamaClient(empresa)
    try:
        xml_bytes = client.descargar_xml(facturama_id)
        from app.services import cfdi_pdf_service
        return cfdi_pdf_service.generar_pdf_cfdi(db, cfdi_id, empresa_id, xml_bytes)
    except Exception as e:
        # Fallback al PDF de Facturama si nuestro motor falla
        import logging
        logging.getLogger(__name__).exception("PDF propio fallo, cayendo a Facturama: %s", e)
        return client.descargar_pdf(facturama_id)


def emitir_complemento_pago_multiple(
    db: Session,
    cxc_montos: list[dict],   # [{cxc_id, monto}]
    forma_pago: str,          # "01", "03", etc o nombre
    fecha_pago: datetime | None,
    referencia: str | None,
    notas: str | None,
    empresa_id: int,
) -> dict:
    """Un SOLO CFDI tipo P que ampara pagos a MULTIPLES facturas PPD del mismo cliente.
    Crea un AbonoCxC por cada factura y emite un unico complemento con N RelatedDocuments.
    """
    if not cxc_montos:
        raise ValueError("No seleccionaste facturas")

    forma_map = {
        "EFECTIVO": "01", "CHEQUE": "02", "TRANSFERENCIA": "03",
        "TARJETA_CREDITO": "04", "T_CREDITO": "04",
        "TARJETA_DEBITO": "28", "T_DEBITO": "28",
        "01": "01", "02": "02", "03": "03", "04": "04", "28": "28",
    }
    forma_sat = forma_map.get((forma_pago or "").upper().strip(), "01")
    fecha_pago = fecha_pago or datetime.utcnow()

    # 1. Validar: mismas empresa, todas PPD timbradas, mismo cliente
    docs_cfdis = []
    for row in cxc_montos:
        cxc = db.get(CuentaPorCobrar, int(row["cxc_id"]))
        if not cxc or cxc.pagado:
            raise ValueError(f"CxC {row['cxc_id']} no existe o ya pagada")
        doc = db.get(DocumentoVenta, cxc.documento_id)
        if not doc or doc.empresa_id != empresa_id:
            raise ValueError(f"CxC {row['cxc_id']} pertenece a otra empresa")
        if doc.metodo_pago_sat != "PPD":
            raise ValueError(f"Factura {doc.folio} no es PPD; no puede ir al complemento")
        cfdi_o = db.query(Cfdi).filter(Cfdi.documento_venta_id == doc.id, Cfdi.cancelado == False).first()
        if not cfdi_o:
            raise ValueError(f"Factura {doc.folio} no esta timbrada vigente")
        monto = float(row["monto"])
        if monto <= 0:
            raise ValueError(f"Monto para {doc.folio} debe ser > 0")
        if monto > float(cxc.saldo) + 0.01:
            raise ValueError(f"Monto {monto} excede saldo {cxc.saldo} de {doc.folio}")
        docs_cfdis.append((cxc, doc, cfdi_o, monto))

    cliente_ids = {d[1].cliente_id for d in docs_cfdis}
    if len(cliente_ids) > 1:
        raise ValueError("Todas las facturas deben ser del MISMO cliente para un complemento compartido")

    cliente = db.get(Cliente, docs_cfdis[0][1].cliente_id)
    empresa = db.get(Empresa, empresa_id)

    # 2. Crear AbonoCxC por cada factura (fecha compartida)
    abonos = []
    related_docs = []
    monto_total = 0.0
    for cxc, doc, cfdi_o, monto in docs_cfdis:
        parcialidad = (
            db.query(func.count(AbonoCxC.id))
            .filter(AbonoCxC.cxc_id == cxc.id).scalar() or 0
        ) + 1
        saldo_actual = float(cxc.saldo)
        saldo_anterior = round(saldo_actual, 2)
        saldo_insoluto = round(saldo_actual - monto, 2)
        base = round(monto / (1 + IVA_TASA), 2)
        iva_calc = round(monto - base, 2)

        abono = AbonoCxC(
            cxc_id=cxc.id,
            monto=monto,
            fecha=fecha_pago,
            forma_pago=forma_pago,
            referencia=referencia,
            notas=notas,
        )
        db.add(abono)
        # Actualizar saldo
        cxc.saldo = round(saldo_actual - monto, 2)
        if cxc.saldo <= 0.01:
            cxc.pagado = True
            from app.models.venta import EstatusDocumento
            doc.estatus = EstatusDocumento.PAGADO.value

        related_docs.append({
            "Uuid": cfdi_o.uuid,
            "Serie": cfdi_o.serie or "",
            "Folio": cfdi_o.folio or "",
            "Currency": "MXN",
            "PaymentMethod": "PPD",
            "PartialityNumber": parcialidad,
            "PreviousBalanceAmount": saldo_anterior,
            "AmountPaid": round(monto, 2),
            "ImpSaldoInsoluto": saldo_insoluto,
            "TaxObject": "02",
            "Taxes": [{
                "Total": iva_calc, "Name": "IVA",
                "Base": base, "Rate": IVA_TASA, "IsRetention": False,
            }],
        })
        abonos.append((abono, cfdi_o))
        monto_total += monto

    db.flush()  # para que los abonos tengan ID antes de guardar complementos

    # 3. Payload del CFDI tipo P con todos los RelatedDocuments
    payload = {
        "NameId": "14",
        "CfdiType": "P",
        # NOTA: PaymentForm/PaymentMethod NO deben existir en CFDI tipo P (root).
        # Facturama rechaza con "PaymentForm no debe existir". Los datos de pago
        # viven dentro de Complemento.Payments[].
        "Currency": "XXX",
        "ExpeditionPlace": empresa.codigo_postal,
        "Issuer": {
            "FiscalRegime": empresa.regimen_fiscal, "Rfc": empresa.rfc,
            "Name": (empresa.razon_social or empresa.nombre).upper(),
        },
        "Receiver": {
            "Rfc": cliente.rfc,
            "Name": (cliente.razon_social or cliente.nombre).upper(),
            "FiscalRegime": cliente.regimen_fiscal or "616",
            "TaxZipCode": cliente.codigo_postal or empresa.codigo_postal,
            "CfdiUse": "CP01",
        },
        "Items": [{
            "ProductCode": SAT_CLAVE_PROD_PAGO, "Description": "Pago",
            "Unit": "Actividad", "UnitCode": SAT_CLAVE_UNIDAD_PAGO,
            "Quantity": 1, "UnitPrice": 0, "Subtotal": 0, "Total": 0,
            "TaxObject": "01",
        }],
        "Complemento": {
            "Payments": [{
                "Date": fecha_pago.strftime("%Y-%m-%dT%H:%M:%S"),
                "PaymentForm": forma_sat,
                "Currency": "MXN",
                "Amount": round(monto_total, 2),
                # Para formas bancarias (02/03/04/05/06/28/29) SAT/Facturama requieren
                # el RFC del titular de la cuenta ordenante; el cliente que paga.
                **({"RfcEmisorCuentaOrdenante": cliente.rfc}
                   if forma_sat in {"02", "03", "04", "05", "06", "28", "29"} else {}),
                "RelatedDocuments": related_docs,
            }],
        },
    }

    client = FacturamaClient(empresa)
    try:
        response = client.emitir_pago(payload)
    except FacturamaError as e:
        db.rollback()
        raise ValueError(f"Facturama rechazo complemento multiple: {e}")

    uuid_p = response["Complement"]["TaxStamp"]["Uuid"]

    # 4. Guardar un ComplementoPago por cada abono apuntando al mismo UUID
    for abono, cfdi_o in abonos:
        cp = ComplementoPago(
            cfdi_origen_id=cfdi_o.id,
            abono_cxc_id=abono.id,
            uuid_complemento=uuid_p,
            monto_pagado=float(abono.monto),
            fecha_pago=fecha_pago,
        )
        db.add(cp)

    db.commit()

    # Enviar correo con XML+PDF al cliente (si tiene correo configurado)
    try:
        facturama_id_p = response.get("Id")
        if cliente.correo and email_service.smtp_configurado() and facturama_id_p:
            xml_bytes = client.descargar_xml(facturama_id_p)
            pdf_bytes = client.descargar_pdf(facturama_id_p)
            email_service.enviar_cfdi(
                destinatario=cliente.correo,
                nombre_destinatario=cliente.razon_social or cliente.nombre,
                uuid=uuid_p,
                serie=response.get("Serie", ""),
                folio=str(response.get("Folio", "")),
                rfc_emisor=empresa.rfc,
                razon_social_emisor=empresa.razon_social or empresa.nombre,
                xml_bytes=xml_bytes, pdf_bytes=pdf_bytes,
                cc=_parsear_correos_adicionales(getattr(cliente, "correos_adicionales", None)),
            )
    except Exception:
        pass

    return {
        "uuid": uuid_p,
        "monto_total": round(monto_total, 2),
        "n_facturas": len(docs_cfdis),
        "facturas": [{
            "folio": d[1].folio,
            "monto_aplicado": d[3],
            "saldo_restante": round(float(d[0].saldo), 2),
            "pagada": bool(d[0].pagado),
        } for d in docs_cfdis],
    }


def emitir_complemento_pago(db: Session, abono_id: int, empresa_id: int) -> dict:
    """Emite CFDI Complemento de Pago (tipo P) por un abono a una factura PPD timbrada.

    Reglas SAT 4.0:
    - El CFDI base de Pago no lleva conceptos con monto (Subtotal=Total=0)
    - El monto y desglose va en el complemento Payments[].RelatedDocuments[]
    - Parcialidad es incremental (1, 2, 3...) por cada abono a la misma factura
    - PreviousBalanceAmount = saldo antes del abono
    - AmountPaid = monto del abono
    - ImpSaldoInsoluto = saldo despues del abono
    - Si el CFDI original llevaba IVA 16%, los Taxes del RelatedDocument
      desglosan IVA proporcional al monto pagado.
    """
    abono = db.get(AbonoCxC, abono_id)
    if not abono:
        raise ValueError("Abono no existe")
    cxc = db.get(CuentaPorCobrar, abono.cxc_id)
    if not cxc:
        raise ValueError("CxC no existe")
    doc = db.get(DocumentoVenta, cxc.documento_id)
    if not doc or doc.empresa_id != empresa_id:
        raise ValueError("Documento de otra empresa")
    if doc.tipo != "FACTURA":
        raise ValueError("Solo se puede emitir complemento de pago sobre FACTURAs PPD")
    if doc.metodo_pago_sat != "PPD":
        raise ValueError("La factura no es PPD; no requiere complemento de pago")

    cfdi_origen = db.query(Cfdi).filter(Cfdi.documento_venta_id == doc.id).first()
    if not cfdi_origen or cfdi_origen.cancelado:
        raise ValueError("La factura no esta timbrada o esta cancelada")

    # No re-emitir si ya hay complemento por este abono
    if abono.id:
        existente = db.query(ComplementoPago).filter(
            ComplementoPago.abono_cxc_id == abono.id
        ).first()
        if existente:
            raise ValueError(f"Este abono ya tiene complemento UUID {existente.uuid_complemento}")

    cliente = db.get(Cliente, doc.cliente_id)
    empresa = db.get(Empresa, empresa_id)

    # Parcialidad: cuantos abonos anteriores a este existen en la misma CxC
    parcialidad = (
        db.query(func.count(AbonoCxC.id))
        .filter(AbonoCxC.cxc_id == cxc.id, AbonoCxC.id < abono.id)
        .scalar() or 0
    ) + 1

    # Saldo antes del abono = saldo actual + monto del abono
    saldo_actual = float(cxc.saldo)  # despues del abono
    monto = float(abono.monto)
    saldo_anterior = round(saldo_actual + monto, 2)
    saldo_insoluto = round(saldo_actual, 2)

    # IVA proporcional al monto pagado (asumiendo factura original con 16%)
    base = round(monto / (1 + IVA_TASA), 2)
    iva = round(monto - base, 2)

    # Mapeo de forma de pago: el abono guarda nombres ("EFECTIVO", "TRANSFERENCIA")
    # o codigos directos ("01", "03"). Resolvemos a codigo SAT.
    forma_map = {
        "EFECTIVO": "01", "CHEQUE": "02", "TRANSFERENCIA": "03",
        "TARJETA_CREDITO": "04", "T_CREDITO": "04",
        "TARJETA_DEBITO": "28", "T_DEBITO": "28",
        "01": "01", "02": "02", "03": "03", "04": "04", "28": "28",
    }
    forma_sat = forma_map.get((abono.forma_pago or "").upper().strip(), "01")

    fecha_pago = abono.fecha.strftime("%Y-%m-%dT%H:%M:%S")

    # Para formas de pago bancarias (02 Cheque, 03 Transferencia, 04 TC, 05 Monedero,
    # 06 Dinero electronico, 28 TD, 29 Tarjeta servicios), SAT/Facturama requieren al
    # menos un dato del titular de la cuenta ordenante. El cliente es quien paga, asi
    # que su RFC satisface como "dueño de la cuenta que origino la transferencia".
    # (Para dar mas detalle, agregariamos CuentaOrdenante con los ultimos 4 digitos
    # de la CLABE, pero SAT no lo exige obligatorio.)
    _pago_bancario = forma_sat in {"02", "03", "04", "05", "06", "28", "29"}
    # Facturama/SAT exigen info de cuenta ordenante (quien paga = cliente) y
    # beneficiaria (quien cobra = empresa emisora) cuando la forma de pago es
    # bancaria. Usamos los RFC como "titulares" y un placeholder de cuenta.
    _ref_cuenta = (getattr(abono, "referencia", None) or "0000000000").strip()
    _ref_cuenta = "".join(c for c in _ref_cuenta if c.isdigit())[-10:] or "0000000000"
    _cuenta_ordenante = {
        "RfcEmisorCuentaOrdenante": cliente.rfc,
        "CtaOrdenante": _ref_cuenta,
        "RfcEmisorCuentaBeneficiario": empresa.rfc,
        "CtaBeneficiario": _ref_cuenta,
    } if _pago_bancario else {}

    payload = {
        "NameId": "14",
        "CfdiType": "P",
        # NOTA: PaymentForm/PaymentMethod NO deben existir en CFDI tipo P (root).
        # Facturama rechaza con "PaymentForm no debe existir". Los datos de pago
        # viven dentro de Complemento.Payments[].
        "Currency": "XXX",  # Para CFDI P el sat marca XXX (sin moneda)
        "ExpeditionPlace": empresa.codigo_postal,
        "Issuer": {
            "FiscalRegime": empresa.regimen_fiscal,
            "Rfc": empresa.rfc,
            "Name": (empresa.razon_social or empresa.nombre).upper(),
        },
        "Receiver": {
            "Rfc": cliente.rfc,
            "Name": (cliente.razon_social or cliente.nombre).upper(),
            "FiscalRegime": cliente.regimen_fiscal or "616",
            "TaxZipCode": cliente.codigo_postal or empresa.codigo_postal,
            "CfdiUse": "CP01",  # Pagos
        },
        "Items": [{
            "ProductCode": SAT_CLAVE_PROD_PAGO,
            "Description": "Pago",
            "Unit": "Actividad",
            "UnitCode": SAT_CLAVE_UNIDAD_PAGO,
            "Quantity": 1,
            "UnitPrice": 0,
            "Subtotal": 0,
            "Total": 0,
            "TaxObject": "01",
        }],
        "Complemento": {
            "Payments": [{
                "Date": fecha_pago,
                "PaymentForm": forma_sat,
                "Currency": "MXN",
                "Amount": round(monto, 2),
                **_cuenta_ordenante,
                "RelatedDocuments": [{
                    "Uuid": cfdi_origen.uuid,
                    "Serie": cfdi_origen.serie or "",
                    "Folio": cfdi_origen.folio or "",
                    "Currency": "MXN",
                    "PaymentMethod": "PPD",
                    "PartialityNumber": parcialidad,
                    "PreviousBalanceAmount": saldo_anterior,
                    "AmountPaid": round(monto, 2),
                    "ImpSaldoInsoluto": saldo_insoluto,
                    "TaxObject": "02",
                    "Taxes": [{
                        "Total": iva,
                        "Name": "IVA",
                        "Base": base,
                        "Rate": IVA_TASA,
                        "IsRetention": False,
                    }],
                }],
                # Resumen de impuestos a nivel Pago (ImpuestosP en XML SAT).
                # Facturama lo exige implicitamente cuando los RelatedDocuments
                # llevan Taxes, aunque la doc diga opcional.
                "Taxes": [{
                    "Total": iva,
                    "Name": "IVA",
                    "Base": base,
                    "Rate": IVA_TASA,
                    "IsRetention": False,
                }],
            }],
        },
    }

    client = FacturamaClient(empresa)
    try:
        response = client.emitir_pago(payload)
    except FacturamaError as e:
        # Log del payload completo para diagnostico rapido cuando Facturama rechaza
        import json as _json
        import logging as _logging
        _logging.getLogger(__name__).error(
            "COMPLEMENTO RECHAZADO Facturama. Payload: %s",
            _json.dumps(payload, default=str, ensure_ascii=False)
        )
        raise ValueError(f"Facturama rechazo complemento: {e}")

    uuid_p = response["Complement"]["TaxStamp"]["Uuid"]
    facturama_id_p = response.get("Id")
    fecha_str = response["Complement"]["TaxStamp"]["Date"].replace("Z", "")

    # Guardamos un Cfdi tipo P y tambien un ComplementoPago para el ligue al abono
    cfdi_p = Cfdi(
        documento_venta_id=doc.id,
        uuid=uuid_p,
        serie=response.get("Serie", ""),
        folio=str(response.get("Folio", "")),
        fecha_timbrado=datetime.fromisoformat(fecha_str.split("+")[0]),
        rfc_emisor=response["Issuer"]["Rfc"],
        rfc_receptor=response["Receiver"]["Rfc"],
        total=monto,
        tipo_comprobante="P",
        respuesta_pac=response,
        xml_url=f"facturama://{facturama_id_p}/xml" if facturama_id_p else None,
        pdf_url=f"facturama://{facturama_id_p}/pdf" if facturama_id_p else None,
    )
    # ojo: hay un unique en documento_venta_id; CFDI tipo P no debe compartirlo
    # Solucion: dejarlo nullable. Pero por ahora insertamos el ComplementoPago
    # y NO insertamos Cfdi tipo P para no chocar el unique.

    cp = ComplementoPago(
        cfdi_origen_id=cfdi_origen.id,
        abono_cxc_id=abono.id,
        uuid_complemento=uuid_p,
        monto_pagado=monto,
        fecha_pago=abono.fecha,
        forma_pago_sat=forma_sat,
        moneda="MXN",
        xml_url=f"facturama://{facturama_id_p}/xml" if facturama_id_p else None,
    )
    db.add(cp)
    db.commit()

    # Enviar por correo via SMTP propio
    if cliente.correo and email_service.smtp_configurado() and facturama_id_p:
        try:
            xml_bytes = client.descargar_xml(facturama_id_p)
            pdf_bytes = client.descargar_pdf(facturama_id_p)
            email_service.enviar_cfdi(
                destinatario=cliente.correo,
                nombre_destinatario=cliente.razon_social or cliente.nombre,
                uuid=uuid_p,
                serie=cfdi_p.serie,
                folio=cfdi_p.folio,
                rfc_emisor=empresa.rfc,
                razon_social_emisor=empresa.razon_social or empresa.nombre,
                xml_bytes=xml_bytes, pdf_bytes=pdf_bytes,
                cc=_parsear_correos_adicionales(getattr(cliente, "correos_adicionales", None)),
            )
        except Exception:
            pass

    return {
        "ok": True,
        "uuid": uuid_p,
        "parcialidad": parcialidad,
        "monto": monto,
        "saldo_insoluto": saldo_insoluto,
        "facturama_id": facturama_id_p,
    }
