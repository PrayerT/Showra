import { type CSSProperties } from 'react';

const glow = (
  style: CSSProperties,
  color: string,
  animation: string,
): CSSProperties => ({
  position: 'fixed',
  zIndex: 0,
  pointerEvents: 'none',
  borderRadius: '50%',
  background: `radial-gradient(circle, ${color}, rgba(5,150,105,0) 70%)`,
  ...style,
  animation,
});

const GRAIN =
  "url(\"data:image/svg+xml,%3Csvg viewBox='0 0 256 256' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.8' numOctaves='4' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E\")";

const AppBackground = () => (
  <>
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 0,
        pointerEvents: 'none',
        background:
          'radial-gradient(130% 100% at 50% 30%, #ffffff 0%, #eef5f0 46%, #e2eee6 100%)',
      }}
    />
    <div
      style={glow(
        { top: '-16%', left: '-10%', width: '58vw', height: '58vw', filter: 'blur(60px)' },
        'rgba(16, 185, 129, 0.28)',
        'sl-drift-a 30s ease-in-out infinite',
      )}
    />
    <div
      style={glow(
        { top: '6%', right: '-14%', width: '54vw', height: '54vw', filter: 'blur(66px)' },
        'rgba(20, 184, 166, 0.26)',
        'sl-drift-b 36s ease-in-out infinite',
      )}
    />
    <div
      style={glow(
        { bottom: '-24%', left: '12%', width: '52vw', height: '52vw', filter: 'blur(72px)' },
        'rgba(5, 150, 105, 0.22)',
        'sl-drift-c 32s ease-in-out infinite',
      )}
    />
    <div
      style={glow(
        { bottom: '4%', right: '0%', width: '40vw', height: '40vw', filter: 'blur(76px)' },
        'rgba(34, 211, 238, 0.18)',
        'sl-drift-d 40s ease-in-out infinite',
      )}
    />
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1,
        pointerEvents: 'none',
        opacity: 0.035,
        mixBlendMode: 'multiply',
        backgroundImage: GRAIN,
        backgroundSize: '256px 256px',
      }}
    />
  </>
);

export { AppBackground };
