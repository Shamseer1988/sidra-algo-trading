import Image from "next/image";

// The Sidra brand, in one place. The icon is the artwork from branding/; the
// wordmark is text rather than the logo image, so it takes the theme's colours
// in light and dark mode instead of a fixed dark background.

export function BrandIcon({ size = 36, className = "" }: { size?: number; className?: string }) {
  return (
    <Image
      src="/brand/sidra-icon.svg"
      alt="Sidra"
      width={size}
      height={size}
      unoptimized
      priority
      className={`shrink-0 ${className}`}
    />
  );
}

export function BrandWordmark({ compact = false }: { compact?: boolean }) {
  return (
    <span className="min-w-0 leading-none">
      <span className={`block font-extrabold tracking-tight text-white ${compact ? "text-base" : "text-lg"}`}>
        Sidra<span className="text-amber-300">.</span>
      </span>
      <span className="mt-1 block text-[9px] font-semibold tracking-[.28em] text-violet-400">ALGO TRADING</span>
    </span>
  );
}

export function BrandLockup({ size = 36, compact = false }: { size?: number; compact?: boolean }) {
  return (
    <span className="flex items-center gap-3">
      <BrandIcon size={size} />
      <BrandWordmark compact={compact} />
    </span>
  );
}
