/// Static set of verified non-auctionable STALZONE item IDs (ported verbatim from `non_auction_seed.py`).
pub const KNOWN_NON_AUCTION_IDS: &[&str] = &[
    "0ndk", "0nok", "0r211", "0r2my", "0r2qk", "0r3nd", "0r3or", "0r429", "0r4gy", "0r4q9",
    "0rdjd", "0rl9k", "0rn6r", "0rn7d", "0rq2k", "0rq99", "0rqkk", "19rzg", "1pnr", "1r762",
    "1rdk6", "1rjqr", "1rjvr", "1rk32", "1rk7g", "1rkz2", "1rl4r", "1rpl6", "1rpr1", "2o900",
    "2o9w0", "2od90", "2odq0", "2ody0", "2olgl", "2ollv", "2olnv", "2on45", "2onjv", "2oq75",
    "2oqdl", "2oqll", "2oqnl", "2ovo6", "2ovr0", "2ovwm", "2v9v", "2vvv", "3d11", "3g991",
    "3gd2k", "3gnk5", "3gnl1", "3gr1z", "3gr6z", "3grdz", "3grwz", "4q09p", "4q0gl", "4q0lp",
    "4q0rl", "4q11j", "4q12o", "4q17r", "4q1nj", "4qg3p", "4ql0r", "4ql1r", "4ql2r", "4qn2o",
    "4qn6j", "4qn7r", "4qnnj", "4qnzl", "512o", "51zo", "5l1l0", "5l1yg", "5l6k4", "5ld1g",
    "5ldkg", "5ldno", "5ldrg", "5ldwg", "5ldz4", "5lggo", "5lgno", "5lgo1", "5ln3q", "5ln40",
    "5ln7q", "5lngo", "5lnjq", "5lno1", "5lnq4", "5lny1", "5lo3o", "5logg", "5lz3g", "5wd1",
    "6w0zp", "6w5jj", "6w61n", "6w620", "6w6lp", "6wgj6", "6wgwy", "6wr0j", "6wr5j", "6wrqj",
    "6wz1n", "6wz6n", "6wzzn", "7966", "7l559", "7l569", "7l5g9", "7l5n9", "7lm56", "7ln2j",
    "7lnj7", "7lno6", "7lrj3", "7lrm3", "7lry3", "7lrz3", "7lyd3", "7lzdr", "7lzl7", "9692y",
    "969kl", "969vq", "96m4w", "96mn0", "96mr0", "96w1y", "96w5q", "96wvq", "96y6z", "96yz0",
    "9y4q", "9ygq", "9yyq", "dkln", "dmgqj", "dmgw2", "dmjog", "dmjz2", "dmk65", "dmk95",
    "dmq75", "dmqg5", "dmqk5", "dmv0g", "dmv6j", "dmvog", "dmvvg", "dmypg", "g3ln", "g405g",
    "g4310", "g434p", "g43k0", "g4m2p", "g4m46", "g4m6p", "g4mz5", "g4v16", "g4v2p", "g4vj5",
    "g4y25", "g4ym6", "gd06", "glnp", "j053g", "j33l", "j5krg", "j5l37", "j5l77", "j5lk7",
    "j5lm4", "j5ly4", "j5od6", "j5oq0", "j5ovl", "j5v6l", "j5vz0", "jmp6", "k3kj", "k3oj",
    "knl30", "knl43", "knl70", "knlo3", "knlq0", "knm5y", "knmgj", "knmpy", "knmy3", "knoz0",
    "knqly", "knqmy", "knqvy", "knv1p", "knv5y", "knvvj", "knvwj", "krn3p", "l332", "l3n2",
    "ly2d1", "ly2rk", "ly2v2", "ly2z2", "ly30j", "ly3kj", "ly3w1", "lyl3j", "lyl7j", "lylqq",
    "lyn5j", "lyv22", "lyv42", "lyv9k", "lyvv2", "m023j", "m02dj", "m02jr", "m034j", "m03nr",
    "m03w7", "m062y", "m06k2", "m06vy", "m0m5k", "m0m7j", "m0mvk", "m0v1y", "m0v5k", "m0vkk",
    "m0vmk", "n4229", "n42g1", "n42q9", "n42y9", "n4363", "n4p76", "n4r21", "n4vo6", "nv63",
    "o3d5", "ok096", "ok995", "ok9j5", "ok9m5", "ok9p6", "ok9w5", "ok9z6", "okdno", "okmym",
    "okvr4", "p262", "p2k2", "p611d", "p613d", "p614d", "p615w", "p635w", "p69o5", "p6mg4",
    "p6r05", "p6r26", "p6r76", "p92d", "p99d", "pjn64", "qj23j", "qj26k", "qj2l9", "qj2yj",
    "qjg3j", "qjgg4", "qjgr4", "qjogj", "qjoz3", "qjv99", "rgoz", "rw1pg", "rw26v", "rw2d5",
    "rw2vv", "rw2yy", "rw2zz", "rwg9l", "rwgmg", "rwnzv", "rwrng", "rwz0z", "rwz6v", "rwzqz",
    "rwzzz", "v667", "v6y7", "vj14r", "vj1kp", "vj20r", "vj297", "vj40r", "vj447", "vj497",
    "vjr7n", "vjryn", "vjy5n", "vyqd", "w42z", "w4wz", "wj49p", "wj4lp", "wj66z", "wj6l2",
    "wj6m3", "wj71z", "wj732", "wj7l2", "wj7nd", "wjg72", "wjgq3", "wjo4p", "wjowd", "y30dw",
    "y32gk", "y32j0", "y32nk", "y32o3", "y32v3", "y32z0", "y352k", "y3720", "y375z", "y37dz",
    "y37kw", "y37qz", "y3jj0", "y3jp0", "y3kyz", "y3q3o", "yq90", "yqk0", "yw7k", "z4v9",
    "zjqk", "zq3n", "zz22k", "zz23y", "zz2dn", "zz2g9", "zz2ky", "zz2lk", "zz2vm", "zz2wy",
    "zz742", "zz7j2", "zz7m9", "zz7q2", "zz7q9", "zzjk2", "zzjzn", "zzl2k", "zzl6m", "zzllk",
    "zzlpk", "zzlvm", "zzlwy", "zzqo2", "zzy9m",
];

pub fn is_known_non_auction(item_id: &str) -> bool {
    KNOWN_NON_AUCTION_IDS.binary_search(&item_id).is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_seed_is_sorted_for_binary_search() {
        for pair in KNOWN_NON_AUCTION_IDS.windows(2) {
            assert!(
                pair[0] < pair[1],
                "KNOWN_NON_AUCTION_IDS not strictly sorted: {} >= {}",
                pair[0],
                pair[1]
            );
        }
        assert!(is_known_non_auction("0ndk"));
        assert!(is_known_non_auction("zzy9m"));
        assert!(!is_known_non_auction("40vn"));
    }
}
