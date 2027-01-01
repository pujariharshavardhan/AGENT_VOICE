import { Badge } from "./ui";
import { headlineLine, isTopicWatcher, safeHeadlineUrl, watcherTopic, type TopicWatcherLike } from "../lib/watcherText";

/** For news.topic watchers: a 'Topic' badge with the topic name and the last headline AYRA saw.
 *  Renders nothing for other watcher kinds, so it can be dropped into any watcher row. */
export function WatcherTopicBadge({ watcher, compact = false }: { watcher: TopicWatcherLike; compact?: boolean }) {
  if (!isTopicWatcher(watcher)) return null;
  const topic = watcherTopic(watcher);
  const line = headlineLine(watcher, compact ? 60 : 110);
  const href = safeHeadlineUrl(watcher);
  const full = watcher.lastHeadline?.title ?? "";
  return (
    <span className="inline-flex min-w-0 max-w-full items-center gap-2">
      <Badge tone="think">
        Topic{topic && <span className="font-medium">· {topic}</span>}
      </Badge>
      {href ? (
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer nofollow"
          title={full}
          className="min-w-0 truncate text-caption text-muted underline-offset-2 hover:text-ink hover:underline"
        >
          {line}
        </a>
      ) : (
        <span className="min-w-0 truncate text-caption text-muted" title={full || undefined}>
          {line}
        </span>
      )}
    </span>
  );
}

export default WatcherTopicBadge;
