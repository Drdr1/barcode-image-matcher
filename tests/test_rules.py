import csv

from imgmatch.catalog import Product, load_catalog, valid_ean
from imgmatch.match import Candidate, Config, score
from imgmatch.text import Quantity, parse_quantities, parse_quantity, percents, tokens

CFG = Config()
P = Product("8600000000012", "Dolina jogurt 2,8% 500g", parse_quantity("500g"))


def cand(title, **kw):
    kw.setdefault("domain", "shop.test")
    return Candidate("serper", title, "http://img.test/x.jpg", **kw)


def test_sizes_written_differently_are_the_same_size():
    assert parse_quantity("0,5 kg") == parse_quantity("500 gr") == parse_quantity("500G") == Quantity(1, 500.0, "g")
    assert parse_quantity("1.5L") == parse_quantity("1500 ml") == Quantity(1, 1500.0, "ml")
    assert parse_quantity("6x0,33l") == parse_quantity("6 × 330 ml") == Quantity(6, 330.0, "ml")
    assert parse_quantity("pivo 330ml 6 pack") == Quantity(6, 330.0, "ml")


def test_cyrillic_and_latin_names_compare_equal():
    assert tokens("Јогурт воћни јагода 500 г".replace("г", "g")) == tokens("jogurt voćni jagoda 500g")
    assert parse_quantity("Пиво светло 500 мл") == Quantity(1, 500.0, "ml")
    assert tokens("Šumadinka ČOKOLADA lešnik") == ["sumadinka", "cokolada", "lesnik"]


def test_words_that_only_look_like_units_are_not_sizes():
    assert parse_quantities("100 gradi 2 lica") == []
    assert percents("mleko 2,8% 1l") == {2.8}


def test_correct_size_matches_and_wrong_size_is_rejected_before_download():
    assert score(P, cand("Dolina jogurt 2,8% 0,5kg | shop"), CFG).status == "match"
    d = score(P, cand("Dolina jogurt 2,8% 1kg | shop"), CFG)
    assert (d.status, d.reasons) == ("reject", ["wrong_pack_size"])


def test_multipacks_are_rejected():
    assert score(P, cand("Dolina jogurt 2,8% 6x500g"), CFG).reasons == ["multipack"]
    assert score(P, cand("Dolina jogurt 2,8% 500g multipack"), CFG).reasons == ["multipack"]
    six = Product("8600000000029", "Vrelo pivo svetlo", parse_quantity("6x0,33l"))
    assert score(six, cand("Vrelo pivo svetlo 6x330ml"), CFG).status == "match"
    assert score(six, cand("Vrelo pivo svetlo 0,33l"), CFG).reasons == ["multipack"]


def test_other_variant_is_not_a_match():
    assert score(P, cand("Dolina jogurt 1% 500g"), CFG).reasons == ["variant_mismatch"]
    fruit = Product("8600000000036", "Dolina jogurt voćni jagoda", parse_quantity("500g"))
    assert score(fruit, cand("Dolina jogurt voćni breskva 500g"), CFG).status != "match"
    flour = Product("8600000000043", "Stari Mlin brašno tip 400", parse_quantity("1kg"))
    assert score(flour, cand("Stari Mlin brašno tip 500 1kg"), CFG).status != "match"


def test_stock_sites_and_small_images_are_rejected_from_metadata_alone():
    assert score(P, cand("Dolina jogurt 2,8% 500g", domain="www.shutterstock.com"), CFG).reasons == ["watermark_source"]
    assert score(P, cand("Dolina jogurt 2,8% 500g", width=150, height=150), CFG).reasons == ["low_resolution"]


def test_barcode_on_the_source_page_counts_as_evidence():
    d = score(P, cand("Dolina jogurt 2,8% 500 g", page_url="https://shop.test/p/8600000000012"), CFG)
    assert d.status == "match" and "barcode_on_source" in d.reasons
    wrong = score(P, cand("Dolina jogurt 2,8% 1kg", page_url="https://shop.test/p/8600000000012"), CFG)
    assert wrong.status == "reject"


def test_title_without_a_size_is_uncertain_not_matched():
    d = score(P, cand("Dolina jogurt 2,8%"), CFG)
    assert d.status == "uncertain" and "pack_size_not_stated" in d.reasons


def test_catalog_is_reduced_to_unique_valid_barcodes(tmp_path):
    assert valid_ean("4006381333931") and not valid_ean("4006381333932") and valid_ean("96385074")
    path = tmp_path / "c.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["barcode", "name", "quantity", "price", "store"])
        w.writerow(["4006381333931", "Dolina jogurt 2,8%", "500g", "1", "a"])
        w.writerow(["4006381333931", "DOLINA JOGURT 2,8% 0,5kg", "", "1", "b"])
        w.writerow(["4006381333931", "Долина јогурт 2,8%", "500 gr", "1", "c"])
        w.writerow(["4006381333931", "Dolina jogurt 2,8%", "1kg", "1", "d"])
        w.writerow(["4006381333932", "bad check digit", "1kg", "1", "a"])
    products, stats = load_catalog(str(path))
    assert stats == {"rows": 5, "unique_barcodes": 1, "invalid_barcodes": 1, "size_conflicts": 1}
    assert products[0].qty == Quantity(1, 500.0, "g") and products[0].stores == 4
