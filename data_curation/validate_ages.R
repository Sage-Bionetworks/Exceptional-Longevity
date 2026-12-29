# validate_ages.R
# Checks age values in ELITE human metadata files without Curator (ADM-8280).
#
# READ-ONLY: nothing is written to Synapse, and no result files are saved.
# Ages over 109 are never printed; the report shows "<over 109>" instead.
#
# Rule (ADTR 1-1.0 Data Ingress SOP): exact ages up to 109; over 109 is "110+".

library(synapser)

# ---- 1. Settings: edit these -------------------------------------------------

# HUMAN metadata files only (.csv, .tsv, .txt, .xlsx, .xls; first sheet is read).
# Leave non-human files out: this limit does not apply to them.
FILES <- c("synXXXXXXXX", "synYYYYYYYY")

# "staging": ages over 109 are counted but allowed (contributor sent exact ages)
# "release": ages over 109 fail and must be changed to 110+
STAGE <- "release"

# ---- 2. Rules ----------------------------------------------------------------

AGE_COLUMNS <- c("age", "specimenAge", "samplingAge")
ID_COLUMNS  <- c("individualID", "specimenID")
NA_TERMS    <- c("Unknown", "Not collected", "Not applicable", "Not specified")

# Same rule as the regex in modules/individual/age.csv
VALID_AGE <- paste0(
  "^(([0-9]|[1-9][0-9]|10[0-9])(\\.[0-9]+)?|110\\+|",
  "Unknown|Not\\scollected|Not\\sapplicable|Not\\sspecified)$"
)

check_ages <- function(x, stage) {
  raw <- ifelse(is.na(x), "", as.character(x))
  val <- trimws(raw)
  n   <- length(val)

  is_num  <- grepl("^[0-9]+(\\.[0-9]+)?$", val)
  num     <- rep(NA_real_, n)
  num[is_num] <- as.numeric(val[is_num])
  na_hit  <- match(tolower(val), tolower(NA_TERMS))

  over    <- is_num & num >= 110
  top_bin <- grepl("^(>\\s*109|>=\\s*110|\u2265\\s*110|109\\s*\\+|110\\s*\\+)$", val)
  binned  <- grepl("^[0-9.]+\\s*(-|\u2013|to)\\s*[0-9.]+$", val) |
             grepl("^[<>\u2264\u2265]=?\\s*[0-9.]+$", val) |
             grepl("^[0-9.]+\\s*\\+$", val)

  # Any number of 110 or more inside the text, e.g. "112+" or "112 years"
  nums    <- regmatches(val, gregexpr("[0-9]+(\\.[0-9]+)?", val))
  any_110 <- vapply(nums, function(k) any(as.numeric(k) >= 110), logical(1))
  all_110 <- vapply(nums, function(k) length(k) > 0 && all(as.numeric(k) >= 110), logical(1))
  top_bin <- top_bin | (binned & all_110 & !grepl("^[<\u2264]", val))
  hide    <- any_110 & !grepl("^(>=\\s*110|\u2265\\s*110|110\\s*\\+)$", val)

  status <- rep("unrecognized", n)
  fix    <- rep("Review by hand", n)
  put <- function(i, s, f) { status[i] <<- s; fix[i] <<- f }

  # Order matters: later lines override earlier ones
  put(binned, "binned", "Ask contributor for exact age")
  put(top_bin, "wrong label", "Change to 110+")
  i <- which(is_num & !over)
  put(i, "wrong format", paste("Change to", format(num[i], trim = TRUE, drop0trailing = TRUE)))
  i <- which(!is.na(na_hit))
  put(i, "wrong format", paste("Change to", NA_TERMS[na_hit[i]]))
  put(val == "", "blank", "Add an age or one of the allowed NA terms")
  put(grepl(VALID_AGE, raw), "ok", "")
  put(over, "over 109", if (stage == "release") "Change to 110+" else "Change to 110+ before release")

  data.frame(
    row = seq_len(n) + 1L,                       # +1 for the header row
    value = ifelse(hide, "<over 109>", raw),
    status = status, fix = fix,
    fails = status != "ok" & !(status == "over 109" & stage == "staging"),
    stringsAsFactors = FALSE
  )
}

# ---- 3. Read files -----------------------------------------------------------

read_metadata <- function(path) {
  ext <- tolower(tools::file_ext(path))
  if (ext %in% c("xlsx", "xls")) {
    df <- as.data.frame(readxl::read_excel(path, col_types = "text", .name_repair = "minimal"))
  } else if (ext %in% c("csv", "tsv", "txt")) {
    df <- read.table(path, sep = if (ext == "csv") "," else "\t", header = TRUE,
                     quote = "\"", comment.char = "", fill = TRUE,
                     colClasses = "character", na.strings = character(0),
                     check.names = FALSE, blank.lines.skip = FALSE)
  } else {
    stop("unsupported file type: .", ext)
  }
  # Excel-saved CSVs are often Windows-1252, which breaks trimws()
  to_utf8 <- function(v) {
    bad <- !is.na(v) & !validUTF8(v)
    v[bad] <- iconv(v[bad], "windows-1252", "UTF-8", sub = "?")
    v
  }
  df[] <- lapply(df, to_utf8)
  names(df) <- trimws(sub("^(\ufeff|\u00ef\u00bb\u00bf)", "", to_utf8(names(df))))
  df
}

check_file <- function(df, file, stage) {
  cols <- which(tolower(names(df)) %in% tolower(AGE_COLUMNS))
  ids  <- which(tolower(names(df)) %in% tolower(ID_COLUMNS))
  if (length(cols) == 0) stop("no age column found")
  if (nrow(df) == 0) stop("file has no rows")
  id <- if (length(ids)) do.call(paste, c(unname(as.list(df[ids])), sep = " / ")) else NA_character_
  do.call(rbind, lapply(cols, function(j) {
    cbind(file = file, column = names(df)[j], id = id, check_ages(df[[j]], stage),
          stringsAsFactors = FALSE)
  }))
}

# ---- 4. Run ------------------------------------------------------------------

run_age_check <- function(files, stage) {
  stage <- match.arg(stage, c("staging", "release"))
  results <- list(); not_checked <- character(0)

  for (f in files) {
    out <- tryCatch({
      ent <- synGet(f, downloadLocation = tempdir(), ifcollision = "overwrite.local")
      on_disk <- ent$path
      res <- tryCatch(check_file(read_metadata(on_disk), f, stage),
                      finally = unlink(on_disk))
      res
    }, error = function(e) {
      not_checked <<- c(not_checked, paste0(f, ": ", conditionMessage(e)))
      NULL
    })
    if (!is.null(out)) results[[f]] <- out
  }

  all  <- if (length(results)) do.call(rbind, unname(results)) else NULL
  fail <- if (is.null(all)) NULL else all[all$fails, ]

  cat("\n==== Age check (", stage, ") ====\n", sep = "")
  if (!is.null(all)) {
    cat("\nValues by file, column and status:\n")
    s <- aggregate(list(n = all$row), all[c("file", "column", "status")], length)
    print(s[order(s$file, s$column, s$status), ], row.names = FALSE)

    cat("\nValues over 109, or already in the top category:\n")
    top <- all$status %in% c("over 109", "wrong label") | all$value == "110+"
    o <- aggregate(list(n = top), all[c("file", "column")], sum)
    print(o, row.names = FALSE)

    if (nrow(fail)) {
      cat("\nFirst 50 of ", nrow(fail), " values to fix (all are in age_issues):\n", sep = "")
      print(head(fail[c("file", "column", "row", "id", "value", "status", "fix")], 50),
            row.names = FALSE)
    }
  }
  if (length(not_checked)) cat("\nNOT CHECKED:\n", paste0("  ", not_checked, "\n"), sep = "")

  passed <- length(not_checked) == 0 && !is.null(all) && nrow(fail) == 0
  cat("\nRESULT:", if (passed) "PASS" else "FAIL", "\n")
  invisible(fail)
}

synLogin()
age_issues <- run_age_check(FILES, STAGE)
