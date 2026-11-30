import { useEffect, useRef, useState } from "react";
import type { AvatarClip } from "../store/avatar";

const SOURCES: Record<AvatarClip, string> = {
  idle: "character/idle.webm",
  talk: "character/talk.webm",
  think: "character/think.webm",
  laugh: "character/laugh.webm",
  wave: "character/wave.webm",
};

/** Циклические клипы; `laugh`/`wave` задуманы одноразовыми. */
const LOOPING: readonly AvatarClip[] = ["idle", "talk", "think"];

interface Layer {
  key: number;
  clip: AvatarClip;
  visible: boolean;
}

/**
 * Видео-сцена с прозрачным фоном и мягким crossfade между клипами.
 * Ассеты — VP9 + alpha из ui/public/character.
 */
export function CharacterStage({
  clip,
  className = "",
  objectFit = "contain",
}: {
  clip: AvatarClip;
  className?: string;
  objectFit?: "contain" | "cover";
}) {
  const counter = useRef(0);
  const [layers, setLayers] = useState<Layer[]>(() => [{ key: 0, clip, visible: true }]);

  useEffect(() => {
    setLayers((previous) => {
      const current = previous[previous.length - 1];
      if (current?.clip === clip) return previous;
      counter.current += 1;
      return [
        ...previous.map((layer) => ({ ...layer, visible: false })),
        { key: counter.current, clip, visible: true },
      ];
    });
  }, [clip]);

  useEffect(() => {
    if (layers.length <= 1) return;
    const timer = window.setTimeout(() => {
      setLayers((previous) => previous.slice(-1));
    }, 700);
    return () => window.clearTimeout(timer);
  }, [layers]);

  return (
    <div className={`relative overflow-hidden ${className}`}>
      {layers.map((layer) => (
        <video
          key={layer.key}
          className={`absolute inset-0 h-full w-full transition-opacity duration-500 ${
            layer.visible ? "opacity-100" : "opacity-0"
          }`}
          style={{ objectFit, background: "transparent" }}
          src={SOURCES[layer.clip]}
          poster="character/poster.png"
          autoPlay
          muted
          loop={LOOPING.includes(layer.clip)}
          playsInline
          preload="auto"
          aria-hidden
          onCanPlay={(event) => {
            void event.currentTarget.play().catch(() => undefined);
          }}
        />
      ))}
    </div>
  );
}
