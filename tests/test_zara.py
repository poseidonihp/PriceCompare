"""Regresiones de precio y stock por color y talla con los datos observados en Zara."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from src.config import Config, EmailConfig, ScraperConfig, TelegramConfig
from src.extractors import ExtractedOffer, extract_offer
from src.scraper import ScrapeError, fetch_offer


zaraBaseUrl = 'https://www.zara.com/co/es/sobrecamisa-comfort-bolsillo-p03183600.html'
blackColorId = 545413208
navyColorId = 545413207
blackProductUrl = f'{zaraBaseUrl}?v1={blackColorId}&v2=2634729'
trackedSize = '13-14 años (164 cm)'
otherSize = '7-8 años (128 cm)'
blockedHtml = '<title>Access Denied</title>'


def _size(name: str = trackedSize, availability: object = 'out_of_stock', price: object = 13990000) -> dict:
    return {'name': name, 'availability': availability, 'price': price}


def _color(sizes: object, color_id: int = blackColorId, exponent: object = -2) -> dict:
    currency = {'code': 'COP', 'exponent': exponent}
    return {'productId': color_id, 'pricing': {'price': {'currency': currency}}, 'sizes': sizes}


def _zara_html(colors: object, content: str = '') -> str:
    payload = json.dumps({'product': {'detail': {'colors': colors}}})
    return f'<main>{content}</main><script>window.zara.viewPayload = {payload};window.zara.ready = true;</script>'


def _black_offer(colors: object, variant: str | None = trackedSize) -> ExtractedOffer:
    return extract_offer(_zara_html(colors), page_url=blackProductUrl, expected_currency='COP', variant=variant)


class ZaraExtractionTests(unittest.TestCase):
    """Comprueba que precio y stock pertenezcan al color y la talla configurados."""

    def test_sold_out_size_ignores_stock_of_other_sizes(self) -> None:
        offer = _black_offer([_color([_size(otherSize, 'in_stock', 9990000), _size()])])
        self.assertEqual(offer, ExtractedOffer(139900.0, False, 'COP', 'zara'))

    def test_restocked_size_is_available_at_its_price(self) -> None:
        for availability in ('in_stock', 'low_on_stock'):
            with self.subTest(availability=availability):
                offer = _black_offer([_color([_size(otherSize), _size(availability=availability, price=9990000)])])
                self.assertEqual(offer, ExtractedOffer(99900.0, True, 'COP', 'zara'))

    def test_url_color_does_not_borrow_stock_from_another_color(self) -> None:
        navy = _color([_size(availability='in_stock', price=9990000)], navyColorId)
        offer = _black_offer([navy, _color([_size()])])
        self.assertEqual((offer.price, offer.available), (139900.0, False))
        self.assertIsNone(_black_offer([navy]).price)

    def test_missing_size_does_not_use_another_size(self) -> None:
        self.assertEqual(_black_offer([_color([_size(otherSize, 'in_stock')])]), ExtractedOffer())

    def test_size_comparison_ignores_case_and_spaces(self) -> None:
        offer = _black_offer([_color([_size()])], variant=' 13-14  AÑOS (164 cm)')
        self.assertEqual((offer.price, offer.available), (139900.0, False))

    def test_without_size_any_available_size_counts(self) -> None:
        offer = _black_offer([_color([_size(), _size(otherSize, 'in_stock')])], variant=None)
        self.assertEqual((offer.price, offer.available), (139900.0, True))

    def test_url_without_color_requires_a_single_color(self) -> None:
        black, navy = _color([_size()]), _color([_size()], navyColorId)
        for colors, expected in (([black], 139900.0), ([black, navy], None)):
            with self.subTest(colors=len(colors)):
                offer = extract_offer(_zara_html(colors), page_url=zaraBaseUrl, variant=trackedSize)
                self.assertEqual(offer.price, expected)

    def test_unknown_availability_is_not_reported_as_stock(self) -> None:
        for availability in ('estado_nuevo', None, ['in_stock']):
            with self.subTest(availability=availability):
                offer = _black_offer([_color([_size(availability=availability)])])
                self.assertEqual((offer.price, offer.available), (139900.0, None))

    def test_currency_exponent_defines_the_decimals(self) -> None:
        for exponent, expected in ((-2, 139900.0), (0, 13990000.0), (None, None), ('x', None), (999, None)):
            with self.subTest(exponent=exponent):
                self.assertEqual(_black_offer([_color([_size()], exponent=exponent)]).price, expected)

    def test_malformed_data_does_not_supply_a_price(self) -> None:
        for price in (0, -1, True, None, 'NaN', {}):
            with self.subTest(price=price):
                self.assertIsNone(_black_offer([_color([_size(price=price)])]).price)
        for colors in (None, 'invalid', [None, 42], [_color(None)], [_color([None, 42])], [{'productId': blackColorId}]):
            with self.subTest(colors=colors):
                self.assertIsNone(_black_offer(colors).price)

    def test_custom_selector_preserves_size_stock(self) -> None:
        html = _zara_html([_color([_size()])], '<span id="custom-price">129.900</span>')
        offer = extract_offer(html, '#custom-price', blackProductUrl, 'COP', trackedSize)
        self.assertEqual(offer, ExtractedOffer(129900.0, False, 'COP', 'selector'))
        self.assertEqual(extract_offer(html, '#missing', blackProductUrl, 'COP', trackedSize).price, 139900.0)

    def test_other_domains_do_not_use_zara_data(self) -> None:
        html = _zara_html([_color([_size()])])
        for host in ('www.zarahome.com', 'www.zara.com.example.test'):
            with self.subTest(host=host):
                page_url = blackProductUrl.replace('www.zara.com', host)
                self.assertIsNone(extract_offer(html, page_url=page_url, variant=trackedSize).price)


class ZaraFetchTests(unittest.TestCase):
    """Recorre la cascada de transporte con respuestas simuladas."""

    def setUp(self) -> None:
        self.config = Config(
            TelegramConfig(False, '', ''), EmailConfig(False, '', 587, '', '', ''),
            ScraperConfig(1, 1, 'local-tests'),
        )

    def _fetch(self, visible_html: str) -> ExtractedOffer:
        with (
            patch('src.scraper._fetch_http_con_reintentos', return_value=blockedHtml),
            patch('src.scraper._fetch_playwright', side_effect=[blockedHtml, visible_html]),
        ):
            return fetch_offer(blackProductUrl, None, self.config, expected_currency='COP', variant=trackedSize)

    def test_visible_browser_supplies_the_offer_after_blocks(self) -> None:
        offer = self._fetch(_zara_html([_color([_size()])]))
        self.assertEqual(offer, ExtractedOffer(139900.0, False, 'COP', 'playwright_visible:zara'))

    def test_retired_size_is_reported_as_an_error(self) -> None:
        with self.assertRaises(ScrapeError):
            self._fetch(_zara_html([_color([_size(otherSize, 'in_stock')])]))


if __name__ == '__main__':
    unittest.main()
