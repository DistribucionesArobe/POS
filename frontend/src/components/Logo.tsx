// Logo de Sistema Mostrador. SVG inline para no depender de assets externos.
// Dos variantes: completo (icono + texto) y compacto (solo icono para sidebar).

type Props = {
  size?: number;
  variant?: "full" | "icon";
  textColor?: string;
  iconColor?: string;
  accentColor?: string;
};

export default function Logo({
  size = 48,
  variant = "full",
  textColor = "#0f172a",
  iconColor = "#0f172a",
  accentColor = "#0d9488",
}: Props) {
  // Icono: "M" como mostrador (base en forma de M) + registradora con pantalla + teclado
  const Icon = (
    <svg viewBox="0 0 64 64" width={size} height={size} xmlns="http://www.w3.org/2000/svg">
      {/* Registradora */}
      <rect x="22" y="12" width="20" height="14" rx="2" fill={iconColor} />
      <rect x="15" y="21" width="10" height="7" rx="1.5" fill={iconColor} />
      {/* Pantalla */}
      <rect x="25" y="15" width="14" height="7" rx="1" fill={accentColor} opacity="0.35" />
      {/* Mostrador en forma de M */}
      <path
        d="M4 30 L4 56 L14 56 L14 40 L22 48 L26 48 L32 40 L38 48 L42 48 L50 40 L50 56 L60 56 L60 30 Z"
        fill={accentColor}
      />
      {/* Linea tope del mostrador */}
      <rect x="4" y="28" width="56" height="4" rx="1" fill={accentColor} />
    </svg>
  );

  if (variant === "icon") return Icon;

  return (
    <div style={{ display: "inline-flex", alignItems: "center", gap: 10 }}>
      {Icon}
      <span style={{
        fontSize: size * 0.55,
        fontWeight: 900,
        letterSpacing: -0.5,
        color: textColor,
        fontFamily: "system-ui, -apple-system, sans-serif",
        lineHeight: 1,
      }}>
        Sistema <span style={{ color: accentColor }}>Mostrador</span>
      </span>
    </div>
  );
}
