/** Agent avatar: maps the server's icon name to a lucide icon in a neutral round chip. */
import {
  Bot,
  BookOpen,
  Briefcase,
  Calendar,
  ChefHat,
  Code2,
  Compass,
  DollarSign,
  GraduationCap,
  HeartPulse,
  Image as ImageIcon,
  Mail,
  Map as MapIcon,
  Music,
  Newspaper,
  PenLine,
  Plane,
  Scale,
  Search,
  Sparkles,
  Terminal,
  Globe,
  BarChart3,
  Home,
  ShoppingCart,
  Languages,
  type LucideIcon,
} from "lucide-react";
import { cx } from "./ui";
import { CATALOG_ICONS } from "./agentIcons.generated";

const ICONS: Record<string, LucideIcon> = {
  bot: Bot,
  book: BookOpen,
  briefcase: Briefcase,
  calendar: Calendar,
  chef: ChefHat,
  cooking: ChefHat,
  code: Code2,
  coder: Code2,
  compass: Compass,
  finance: DollarSign,
  money: DollarSign,
  education: GraduationCap,
  tutor: GraduationCap,
  health: HeartPulse,
  image: ImageIcon,
  art: ImageIcon,
  mail: Mail,
  map: MapIcon,
  music: Music,
  news: Newspaper,
  write: PenLine,
  writer: PenLine,
  pen: PenLine,
  travel: Plane,
  plane: Plane,
  legal: Scale,
  law: Scale,
  search: Search,
  research: Search,
  researcher: Search,
  sparkles: Sparkles,
  terminal: Terminal,
  browser: Globe,
  globe: Globe,
  web: Globe,
  data: BarChart3,
  chart: BarChart3,
  analyst: BarChart3,
  home: Home,
  shopping: ShoppingCart,
  translate: Languages,
  language: Languages,
};

export function agentIcon(name: string | undefined): LucideIcon {
  if (name && CATALOG_ICONS[name]) return CATALOG_ICONS[name];   // exact PascalCase name from the catalogue
  const k = (name ?? "").toLowerCase();
  return ICONS[k] ?? ICONS[k.split(/[-_ ]/)[0] ?? ""] ?? Sparkles;
}

export function AgentAvatar({ icon, size = 28, className, tone }: {
  icon?: string; size?: number; className?: string;
  /** a gradient tile in the agent's category colours (gallery) instead of the neutral round badge */
  tone?: { from: string; to: string };
}) {
  const Icon = agentIcon(icon);
  if (tone)
    return (
      <span
        aria-hidden
        className={cx("relative inline-flex shrink-0 items-center justify-center overflow-hidden rounded-[13px] text-white", className)}
        style={{
          width: size, height: size,
          background: `linear-gradient(135deg, ${tone.from}, ${tone.to})`,
          boxShadow: `inset 0 1px 0 rgb(255 255 255 / 0.35), 0 6px 16px -6px ${tone.to}`,
        }}
      >
        <span className="absolute inset-x-0 top-0 h-1/2 bg-gradient-to-b from-white/25 to-transparent" />
        <Icon size={Math.round(size * 0.5)} strokeWidth={2} className="relative drop-shadow-[0_1px_1px_rgb(0_0_0/0.25)]" />
      </span>
    );
  return (
    <span
      aria-hidden
      className={cx("inline-flex shrink-0 items-center justify-center rounded-full border border-line bg-panel text-ink shadow-[0_1px_2px_rgb(0_0_0/0.05)]", className)}
      style={{ width: size, height: size }}
    >
      <Icon size={Math.round(size * 0.52)} strokeWidth={1.75} />
    </span>
  );
}
