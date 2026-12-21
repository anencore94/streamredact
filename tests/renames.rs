//! A file reader returns the same expression with new local names.
use std::sync::Arc;
use streamredact::{Hit, RenameIndex};

const SOURCE: &[u8] = b"def estimate_quota(units): return units * 137 + 1234567";

#[test]
fn renamed_across_every_cut_and_original_offsets() {
    let index = Arc::new(RenameIndex::compile(&[SOURCE, SOURCE], 12).unwrap());
    let prefix = "새 파일\ncount: ";
    let text = format!("{prefix}def price(count):\n\treturn count*137+1234567");
    let expected = Some(Hit {
        rule: 0,
        start: prefix.len(),
        end: text.len(),
    });
    for cut in 0..=text.len() {
        let mut s = index.scan();
        s.push(&text.as_bytes()[..cut]);
        s.push(&text.as_bytes()[cut..]);
        assert_eq!(s.finish(), expected);
    }
    let mut s = index.scan();
    for b in text.as_bytes().chunks(1) {
        assert_eq!(s.push(b), None);
    }
    assert_eq!(s.push(b";"), expected);
    assert_eq!(s.push(b"ignored"), expected);
    assert_eq!(s.finish(), expected);
}

#[test]
fn unrelated_names_numbers_and_overflow_do_not_match() {
    let index = Arc::new(RenameIndex::compile(&[SOURCE], 12).unwrap());
    for text in [
        "def price(count): return different * 137 + 1234567",
        "def price(price): return price * 137 + 1234567",
        "def price(count): return count * 137 + 12345678",
        "def price(count): return count - 137 + 1234567",
        "def price(count): return count * 137 + 1234567x",
    ] {
        let mut s = index.scan();
        s.push(text.as_bytes());
        assert_eq!(s.finish(), None);
    }
    let mut s = index.scan();
    s.push(b"def ");
    for _ in 0..1000 {
        s.push(&[b'x'; 1024]);
    }
    s.push(b"(count): return count * 137 + 1234567");
    assert_eq!(s.finish(), None);
    for width in [11, 13, 129] {
        assert!(RenameIndex::compile(&[SOURCE], width).is_err());
    }
    assert!(RenameIndex::compile(&[b"a b c d e f g h i j k l"], 12).is_err());
}

#[test]
fn reset_on_unknown_literal_keeps_the_next_window() {
    let index = Arc::new(RenameIndex::compile(&[SOURCE], 12).unwrap());
    let renamed = b"def f(y): return y * 137 + 1234567";
    for prefix in [
        "def f(y): return y * 137 + 909 ",
        "x / ",
        "x if ",
        "x y f y y y f ",
    ] {
        let mut scan = index.scan();
        scan.push(prefix.as_bytes());
        scan.push(renamed);
        assert_eq!(
            scan.finish(),
            Some(Hit {
                rule: 0,
                start: prefix.len(),
                end: prefix.len() + renamed.len()
            })
        );
    }
}

#[test]
fn oversized_word_prefix_preserves_delimiters_pending_words_and_offsets() {
    let index = Arc::new(RenameIndex::compile(&[SOURCE], 12).unwrap());
    let renamed = b"def cost(n): return n * 137 + 1234567";
    for size in [127, 128, 129, 191, 192, 511, 512, 513, 1023, 65536] {
        let run: Vec<_> = b"Ab3_x9Z".iter().copied().cycle().take(size).collect();
        for delimiter in [b' ', b'!', b'\n', 0xff] {
            let mut scan = index.scan();
            scan.push(b"def old");
            scan.push(&run);
            let mut rest = vec![delimiter];
            rest.extend_from_slice(renamed);
            scan.push(&rest);
            let start = 7 + size + 1;
            assert_eq!(
                scan.finish(),
                Some(Hit {
                    rule: 0,
                    start,
                    end: start + renamed.len()
                })
            );
        }
    }
    // Every possible byte in a long block must agree with scalar tokenization.
    for byte in 0..=255 {
        let mut input = vec![b'z'; 700];
        input.push(byte);
        input.extend_from_slice(renamed);
        input.extend_from_slice(&[b' '; 512]);
        let mut single = index.scan();
        single.push(&input);
        let mut pieces = index.scan();
        for part in input.chunks(31) {
            pieces.push(part);
        }
        assert_eq!(single.finish(), pieces.finish(), "byte {byte}");
    }
}
