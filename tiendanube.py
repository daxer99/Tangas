"""
Scraper genérico para tiendas Tiendanube (ej. shedyl.com.ar).

Las tiendas Tiendanube publican todas las variantes del producto como JSON en el
atributo `data-variants` del contenedor del producto (#single-product /
.js-product-container). Cada variante trae:
    option0, option1, option2  -> valores (ej. "85", "Avellana")
    price_number, stock, available, image_url, sku ...
Los NOMBRES de esas opciones ("Talle", "Color") están en los <label for="variation_N">
de los <select> del producto; el orden cambia según el producto, por eso se leen
siempre de ahí.
"""
import json
import re
import urllib.parse

from bs4 import BeautifulSoup

SIZE_WORDS = ('talle', 'talla', 'size', 'medida', 'tamaño', 'numero', 'número')
COLOR_WORDS = ('color', 'colour', 'estampa', 'modelo', 'diseño')


def is_tiendanube(html):
    """True si el HTML parece de una tienda Tiendanube."""
    return ('mitiendanube.com' in html or 'tiendanube:product' in html) and 'data-variants' in html


class TiendanubeScraper:
    def __init__(self, session):
        self.session = session

    # ------------------------------------------------------------------ #
    def scrape_product(self, url, debug=False):
        try:
            url = self.clean_url(url)
            print(f"🔍 [Tiendanube] Scraping URL: {url}")
            r = self.session.get(url, timeout=20)
            r.raise_for_status()
            return self.parse_html(r.text, url, debug)
        except Exception as e:
            print(f"❌ Error en scraping Tiendanube: {e}")
            return {'error': str(e)}

    def parse_html(self, html, url, debug=False):
        soup = BeautifulSoup(html, 'html.parser')
        container = (soup.select_one('#single-product[data-variants]')
                     or soup.select_one('.js-product-container[data-variants]')
                     or soup.select_one('[data-variants]'))
        if not container:
            return {'error': 'No se encontraron los datos del producto (data-variants) en la página'}

        variants = json.loads(container['data-variants'])
        option_names = self.option_names(container, soup, variants)
        size_idx, color_idx = self.size_color_indexes(option_names, variants)

        name = self.meta(soup, 'og:title') or (soup.h1.get_text(strip=True) if soup.h1 else 'Producto')
        name = name.split(' | ')[0].strip()

        # --- talles, colores y disponibilidad ---
        sizes, colors, combos = [], [], []
        for v in variants:
            s = self.opt(v, size_idx) or 'UNICO'
            c = self.opt(v, color_idx) or 'ÚNICO'
            avail = bool(v.get('available')) and (v.get('stock') is None or v.get('stock') > 0)
            combos.append((s, c, avail, v))
            if s not in sizes:
                sizes.append(s)
            if c not in colors:
                colors.append(c)

        availability = {c: {s: False for s in sizes} for c in colors}
        for s, c, avail, _ in combos:
            availability[c][s] = availability[c][s] or avail
        colors = [c for c in colors if any(availability[c].values())]
        availability = {c: availability[c] for c in colors}

        # --- precio: el menor de las variantes disponibles; si cambia por talle, se informa ---
        avail_v = [v for _, _, a, v in combos if a] or variants
        prices = [v.get('price_number') for v in avail_v if v.get('price_number')]
        price = float(min(prices)) if prices else 0.0
        price_by_size = {}
        for s, _, a, v in combos:
            if a and v.get('price_number'):
                price_by_size[s] = min(price_by_size.get(s, float('inf')), float(v['price_number']))
        if len(set(price_by_size.values())) <= 1:
            price_by_size = {}

        # --- imagen ---
        image = self.meta(soup, 'og:image:secure_url') or self.meta(soup, 'og:image')
        if not image:
            image = next((v.get('image_url') for v in avail_v if v.get('image_url')), None)
        if image and image.startswith('//'):
            image = 'https:' + image

        data = {
            'name': name,
            'price': price,
            'price_by_size': price_by_size,
            'image_url': image,
            'sizes_colors': {'sizes': [s for s in sizes if any(availability[c].get(s) for c in colors)] or sizes,
                             'colors': colors,
                             'availability': availability},
            'original_url': url,
        }
        if debug:
            data['diagnostico'] = {
                'plataforma': 'Tiendanube',
                'nombres_opciones': option_names,
                'indice_talle': size_idx,
                'indice_color': color_idx,
                'variantes': [{'opciones': [v.get('option0'), v.get('option1'), v.get('option2')],
                               'precio': v.get('price_number'), 'stock': v.get('stock'),
                               'disponible': v.get('available')} for v in variants],
            }
        print(f"✅ [Tiendanube] {name} | ${price} | Talles {data['sizes_colors']['sizes']} | Colores {colors}")
        return data

    # ------------------------------------------------------------------ #
    def option_names(self, container, soup, variants):
        """Nombres de las opciones en orden option0, option1, option2."""
        names = [None, None, None]
        for sel in container.select('select[id^="variation_"]') or soup.select('select[id^="variation_"]'):
            m = re.match(r'variation_(\d+)', sel.get('id', ''))
            if not m:
                continue
            idx = int(m.group(1)) - 1
            label = soup.find('label', attrs={'for': sel['id']})
            if label and 0 <= idx < 3:
                names[idx] = label.get_text(' ', strip=True).split(':')[0].strip()
        if not any(names):
            # temas sin <select>: tomar los <label> del bloque de variantes en orden
            labels = []
            for l in container.select('.js-product-variants label, .js-product-variants .form-label'):
                t = l.get_text(' ', strip=True).split(':')[0].strip()
                if t and t not in labels:
                    labels.append(t)
            for i, t in enumerate(labels[:3]):
                names[i] = t
        return names

    def size_color_indexes(self, names, variants):
        size_idx = color_idx = None
        for i, n in enumerate(names):
            nl = (n or '').lower()
            if size_idx is None and any(w in nl for w in SIZE_WORDS):
                size_idx = i
            elif color_idx is None and any(w in nl for w in COLOR_WORDS):
                color_idx = i
        # sin nombres: la opción con valores numéricos se toma como talle
        used = [i for i in range(3) if any(v.get(f'option{i}') for v in variants)]
        if size_idx is None:
            for i in used:
                if i != color_idx and all(re.fullmatch(r'[\dXSMLxsml/.\- ]+|[ÚúUu]nico',
                                                       str(v.get(f'option{i}') or '1')) for v in variants):
                    size_idx = i
                    break
        if color_idx is None:
            color_idx = next((i for i in used if i != size_idx), None)
        if size_idx is None:
            size_idx = next((i for i in used if i != color_idx), None)
        return size_idx, color_idx

    @staticmethod
    def opt(v, idx):
        if idx is None:
            return None
        val = v.get(f'option{idx}')
        return str(val).strip() if val not in (None, '') else None

    @staticmethod
    def meta(soup, prop):
        tag = soup.find('meta', attrs={'property': prop}) or soup.find('meta', attrs={'name': prop})
        return tag.get('content', '').strip() if tag and tag.get('content') else None

    @staticmethod
    def clean_url(url):
        """Saca ?entry_path=...&entry_category_id=... (no hacen falta)."""
        p = urllib.parse.urlparse(url.strip())
        return urllib.parse.urlunparse(p._replace(query='', fragment=''))
