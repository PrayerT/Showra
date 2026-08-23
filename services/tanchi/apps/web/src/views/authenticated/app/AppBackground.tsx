import { type CSSProperties } from 'react';

const glow = (style: CSSProperties, color: string, animation: string): CSSProperties => ({
  position: 'fixed',
  zIndex: 0,
  pointerEvents: 'none',
  borderRadius: '50%',
  background: `radial-gradient(circle, ${color}, rgba(5,150,105,0) 68%)`,
  ...style,
  animation,
});

const AppBackground = () => (
  <>
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 0,
        pointerEvents: 'none',
        background:
          'radial-gradient(120% 100% at 50% 38%, #ffffff 0%, #faf9f5 48%, #f5f4ee 100%)',
      }}
    />
    <div
      style={glow(
        { top: '-18%', left: '-12%', width: '55vw', height: '55vw', filter: 'blur(60px)' },
        'rgba(5,150,105,0.06)',
        'sl-drift-a 26s ease-in-out infinite',
      )}
    />
    <div
      style={glow(
        { bottom: '-22%', right: '-10%', width: '60vw', height: '60vw', filter: 'blur(70px)' },
        'rgba(5,150,105,0.05)',
        'sl-drift-b 32s ease-in-out infinite',
      )}
    />
  </>
);

export { AppBackground };
