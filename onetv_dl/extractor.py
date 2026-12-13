"""Экстрактор yt-dlp для страниц видео на 1tv.ru.

Встроенный в yt-dlp экстрактор 1tv сломан после редизайна сайта, поэтому
используем собственный: берём ID видео со страницы и запрашиваем его данные
у того же API, что и плеер сайта (video_materials.json).

Ошибки делятся на два вида:
- expected=True — повтор не поможет (видео по подписке, сайт изменил формат);
- expected=False — временный сбой (не загрузился список качеств), загрузку
  стоит повторить.
"""

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError, int_or_none, unified_strdate, url_or_none

_HLS_TYPE = 'application/x-mpegURL'
_MBR_QUALITY = {'ld': 0, 'sd': 1, 'hd': 2}
_FORMAT_CHANGED = ('Сайт 1tv.ru изменил формат данных, загрузчик нужно обновить. '
                   'Проверьте, открывается ли видео в браузере.')


class FirstTVPageIE(InfoExtractor):
    IE_NAME = '1tv:page'
    IE_DESC = 'Первый канал (страницы видео на 1tv.ru)'
    _VALID_URL = r'https?://(?:www\.)?1tv\.ru/(?P<path>[^?#]+)'

    def _real_extract(self, url):
        try:
            return self._extract(url)
        except (AttributeError, TypeError, KeyError, IndexError, ValueError) as e:
            # Неожиданная структура страницы или JSON — не падаем с трейсбеком.
            raise ExtractorError(f'{_FORMAT_CHANGED} ({type(e).__name__}: {e})', expected=True)

    def _extract(self, url):
        path = self._match_valid_url(url).group('path')
        display_id = path.rstrip('/').rsplit('/', 1)[-1]
        webpage = self._download_webpage(url, display_id)

        # Основной источник ID — meta-тег страницы видео. Запасной ("uid":N)
        # может указывать на соседний ролик, поэтому для него требуем точного
        # совпадения в ответе API.
        video_id = self._search_regex(
            r'ya:ovs:content_id"\s+content="(\d+)', webpage, 'video id', default=None)
        strict = video_id is None
        if strict:
            video_id = self._search_regex(
                r'\\?"uid\\?"\s*:\s*(\d+)', webpage, 'video id', default=None)
        if not video_id:
            raise ExtractorError(
                'На странице не найдено видео. Проверьте ссылку: нужна страница конкретного выпуска.',
                expected=True)

        materials = self._download_json(
            'https://www.1tv.ru/video_materials.json', video_id,
            query={'video_id': video_id}, note='Загрузка данных о видео')
        if not isinstance(materials, list):
            raise ExtractorError(_FORMAT_CHANGED, expected=True)
        materials = [m for m in materials if isinstance(m, dict)]
        if not materials:
            raise ExtractorError('Сайт не вернул данных о видео', expected=True)
        item = next((m for m in materials if str(m.get('uid')) == video_id), None)
        if item is None:
            if strict:
                raise ExtractorError(
                    'Не удалось однозначно определить видео на странице', expected=True)
            item = materials[0]

        formats = self._extract_formats(item, video_id)
        if not formats:
            if item.get('available_to_subscribers'):
                raise ExtractorError('Видео доступно только по подписке', expected=True)
            raise ExtractorError('Не найдено ни одного видеопотока', expected=True)

        return {
            'id': video_id,
            'display_id': display_id,
            'title': str(item.get('title') or '') or self._og_search_title(webpage, default=video_id),
            'duration': int_or_none(item.get('duration')),
            'thumbnail': url_or_none(item.get('poster')),
            'upload_date': unified_strdate(item.get('date_air')),
            'series': item.get('project'),
            'formats': formats,
            'subtitles': self._extract_subtitles(item),
        }

    def _extract_formats(self, item, video_id):
        sources = item.get('sources')
        sources = [s for s in sources if isinstance(s, dict)] if isinstance(sources, list) else []
        hls_urls = [s.get('src') for s in sources
                    if s.get('type') == _HLS_TYPE and url_or_none(s.get('src'))]
        # Плейлист без дорожки субтитров: субтитры берём отдельным файлом.
        hls_url = next((u for u in hls_urls if '.vtt' not in u), None) or next(iter(hls_urls), None)
        mbr = self._extract_mbr_formats(item)
        if hls_url:
            # Без запасного варианта сбой загрузки плейлиста — временная ошибка:
            # пусть всплывёт (expected=False), и загрузка будет повторена.
            formats = self._extract_m3u8_formats(
                hls_url, video_id, 'mp4', m3u8_id='hls', fatal=not mbr,
                note='Загрузка списка качеств')
            if formats:
                return formats
        # Запасной вариант: отдельные mp4-файлы (качаются в один поток).
        return mbr

    def _extract_mbr_formats(self, item):
        mbr = item.get('mbr')
        formats = []
        for entry in mbr if isinstance(mbr, list) else []:
            if not isinstance(entry, dict):
                continue
            src = url_or_none(self._proto_relative_url(str(entry.get('src') or ''), 'https:'))
            if src:
                name = entry.get('name')
                formats.append({
                    'url': src,
                    'format_id': f'http-{name}',
                    'format_note': name,
                    'quality': _MBR_QUALITY.get(name),
                    'ext': 'mp4',
                })
        return formats

    @staticmethod
    def _extract_subtitles(item):
        sub = item.get('sources_subtitles')
        if isinstance(sub, list):
            sub = next((s for s in sub if isinstance(s, dict)), None)
        if not isinstance(sub, dict):
            return {}
        src = url_or_none(sub.get('src'))
        if not src:
            return {}
        return {str(sub.get('track') or 'ru'): [{'url': src, 'ext': 'vtt', 'name': sub.get('label')}]}
