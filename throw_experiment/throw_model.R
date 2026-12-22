# The following code uses arm tracking data from mocapapp to model hits.

# Steps:
#   1. Load and clean up the trial data              
#   2. Clean and smooth the wrist path          
#   3. Find each throw's ball release frame
#   4. Validate throws using elbow check
#   5. Add cup, distance and hit/miss
#   6. Predict where each throw lands using physics
#   7. Model: hit ~ miss_distance + (1 | participant)

# Needs in the same folder:
#   arm_data.csv
#   Trials_spreadsheet.csv,
#   Timestamps.csv,
#   trials_rename.csv

# Setup

library(tidyverse)
setwd(dirname(rstudioapi::getActiveDocumentContext()$path))

# Settings

FS              <- 60     # frames per second
CUTOFF_HZ       <- 15     # smoothing filter cut-off
MAX_STEP_M      <- 0.15   # a bigger wrist move between two frames is a glitch
MAX_REAL_SPEED  <- 8      # a faster forward wrist speed (m/s) is a glitch
PAD_FRAMES      <- 6      # frames also removed either side of a speed glitch
MAX_GAP_FRAMES  <- 30     # longest gap that is filled in

MATCH_WINDOW_S  <- 2      # release must be this close to its footage timestamp
MIN_THROW_GAP_S <- 1      # shortest time between two throws
ELBOW_WINDOW_S  <- 0.3    # elbow peak must be this close to the release
Z_CUTOFF        <- 1      # and at least this many SDs above the trial's mean

TABLE_HEIGHT    <- 0.72   # m
CUP_HEIGHT      <- 0.13   # m
CUP_RADIUS      <- 0.045  # m
G               <- 9.81   # m/s^2
RIM_HEIGHT      <- TABLE_HEIGHT + CUP_HEIGHT

theme_set(theme_bw(base_size = 12) + theme(legend.position = "bottom"))
OUTCOME_COLOURS <- c(Miss = "grey60", Hit = "#d1495b")

# 1. Load and clean up the trial data

# Some trials were run multiple times and because of the rerun they show a
# different trial number. We therefore have to change the trial numbers back to
# 1-10

trials_rename <- read_csv("trials_rename.csv", show_col_types = FALSE)

rename_trial <- function(session_number) {
  new <- trials_rename$Old_Name[match(as.integer(session_number), trials_rename$New_Name)]
  if (anyNA(new)) stop("Trial missing from trials_rename.csv")
  as.integer(new)
}

trials <- read_csv("Trials_spreadsheet.csv", show_col_types = FALSE) %>%
  rename(trial = Trial, participant_ID = `Participant ID`) %>%
  mutate(trial = rename_trial(trial)) %>%
  arrange(trial)

arm_raw <- read_csv("arm_data.csv", show_col_types = FALSE) %>%
  rename(time = `time (s)`) %>%
  mutate(trial = rename_trial(str_extract(trial, "\\d+"))) %>%
  arrange(trial, time)

trial_label <- function(trial) factor(paste("Trial", trial), paste("Trial", 1:10))

# We keep each joint as the average of its markers and correct the axes in data

MARKERS <- list(
  Shoulder = list(Left  = c("LShoulder", "L_shoulder_study"),
                  Right = c("RShoulder", "r_shoulder_study")),
  Elbow    = list(Left  = c("LElbow", "L_lelbow_study", "L_melbow_study"),
                  Right = c("RElbow", "r_lelbow_study", "r_melbow_study")),
  Wrist    = list(Left  = c("LWrist", "L_lwrist_study", "L_mwrist_study"),
                  Right = c("RWrist", "r_lwrist_study", "r_mwrist_study"))
)
AXES <- c(side = "X", up = "Y", fwd = "Z")

arm <- arm_raw %>%
  select(trial, time) %>%
  left_join(trials %>% select(trial, participant_ID, Handedness), by = "trial") %>%
  mutate(frame = round(time * FS))

for (joint in names(MARKERS)) {
  for (axis in names(AXES)) {
    joint_mean <- function(side) {
      rowMeans(arm_raw[paste0(MARKERS[[joint]][[side]], " ", AXES[axis], " (m)")])
    }
    arm[[paste0(joint, "_", axis)]] <-
      if_else(arm$Handedness == "Left", joint_mean("Left"), joint_mean("Right"))
  }
}

# 2. Clean and smooth the wrist path   

library(zoo)

# Zero-lag 4th-order Butterworth filter, run on each stretch without gaps
lowpass <- function(x) {
  filt   <- signal::butter(2, CUTOFF_HZ / (FS / 2), type = "low")
  out    <- rep(NA_real_, length(x))
  runs   <- rle(!is.na(x))
  ends   <- cumsum(runs$lengths)
  starts <- ends - runs$lengths + 1
  for (k in which(runs$values)) {
    idx <- starts[k]:ends[k]
    if (length(idx) > 12) out[idx] <- signal::filtfilt(filt, x[idx])
  }
  out
}

# Remove the bad frames and fill short gaps with a straight line
fill_gaps <- function(x, bad, time) {
  na.approx(if_else(bad, NA_real_, x), x = time, maxgap = MAX_GAP_FRAMES, na.rm = FALSE)
}

# Change per second, from the frame before to the frame after
rate <- function(x, time) (lead(x) - lag(x)) / (lead(time) - lag(time))

arm <- arm %>%
  group_by(trial) %>%
  mutate(
    # Glitch type 1: the wrist jumps between two frames
    step     = sqrt((Wrist_side - lag(Wrist_side))^2 + (Wrist_up - lag(Wrist_up))^2 +
                    (Wrist_fwd - lag(Wrist_fwd))^2),
    jump     = replace_na(step > MAX_STEP_M, FALSE),
    fwd      = fill_gaps(Wrist_fwd, jump, time),
    # Glitch type 2: the smoothed wrist still moves impossibly fast
    too_fast = replace_na(abs(rate(lowpass(fwd), time)) > MAX_REAL_SPEED, FALSE),
    too_fast = rollapply(too_fast, 2 * PAD_FRAMES + 1, any, fill = FALSE, align = "center"),
    glitch   = jump | too_fast,
    # Smoothed position (m) and velocity (m/s)
    fwd      = lowpass(fill_gaps(fwd, too_fast, time)),
    side     = lowpass(fill_gaps(Wrist_side, glitch, time)),
    up       = lowpass(fill_gaps(Wrist_up, glitch, time)),
    v_fwd    = rate(fwd, time),
    v_side   = rate(side, time),
    v_up     = rate(up, time),
    wrist_speed = sqrt(v_fwd^2 + v_side^2 + v_up^2)
  ) %>%
  ungroup()

# Plot: raw and cleaned wrist path
p_clean <- ggplot(arm, aes(time)) +
  geom_line(aes(y = Wrist_fwd, colour = "Raw"), linewidth = 0.3) +
  geom_line(aes(y = fwd, colour = "Cleaned and smoothed"), linewidth = 0.3, na.rm = TRUE) +
  scale_colour_manual(values = c("Raw" = "#e8a33d", "Cleaned and smoothed" = "grey20")) +
  facet_wrap(~ trial_label(trial), ncol = 2, scales = "free_y") +
  labs(x = "Time (s)", y = "Forward wrist position (m)", colour = NULL,
       title = "Wrist path before and after cleaning")
print(p_clean)

# 3. Find each throw's ball release frame

mmss_to_seconds <- function(x) {
  as.numeric(str_extract(x, "^\\d+")) * 60 + as.numeric(str_extract(x, "\\d+$"))
}

timestamps <- read_csv("Timestamps.csv", col_types = cols(.default = "c")) %>%
  mutate(trial = rename_trial(Trial)) %>%
  pivot_longer(starts_with("Throw "), names_to = "throw_no", values_to = "footage_time") %>%
  mutate(throw_no    = parse_number(throw_no),
         timestamp_s = mmss_to_seconds(footage_time) * as.numeric(cam01_fps) / FS +
                       as.numeric(sync_offset_s)) %>%
  select(trial, throw_no, footage_time, timestamp_s) %>%
  arrange(trial, throw_no)

arm <- arm %>%
  group_by(trial) %>%
  mutate(is_peak = !is.na(v_fwd) & v_fwd > 0 &
           v_fwd >= lag(v_fwd, default = -Inf) & v_fwd > lead(v_fwd, default = -Inf)) %>%
  ungroup()

# The release is the fastest forward peak near the timestamp that comes after the
# previous throw and leaves room for the next one
match_throws <- function(ts, peak_times, peak_speeds) {
  chosen   <- rep(NA_real_, length(ts))
  previous <- -Inf
  for (k in seq_along(ts)) {
    if (is.na(ts[k])) next
    later   <- ts[-(1:k)]
    next_ts <- later[!is.na(later)][1]
    latest  <- if (is.na(next_ts)) Inf else next_ts + MATCH_WINDOW_S - MIN_THROW_GAP_S
    ok <- which(abs(peak_times - ts[k]) <= MATCH_WINDOW_S &
                peak_times >= previous + MIN_THROW_GAP_S &
                peak_times <= latest)
    if (length(ok) > 0) {
      chosen[k] <- peak_times[ok[which.max(peak_speeds[ok])]]
      previous  <- chosen[k]
    }
  }
  chosen
}

matches <- timestamps %>%
  group_by(trial) %>%
  group_modify(function(rows, key) {
    peaks <- arm %>% filter(trial == key$trial, is_peak)
    rows %>% mutate(release_time = match_throws(timestamp_s, peaks$time, peaks$v_fwd))
  }) %>%
  ungroup()

cat("\nThrows not found:\n")
matches %>% filter(is.na(release_time)) %>% select(trial, throw_no, footage_time) %>% print()

# One row per throw, with the wrist's position and velocity at release
throws <- matches %>%
  filter(!is.na(release_time)) %>%
  mutate(frame = round(release_time * FS)) %>%
  select(trial, throw_no, frame) %>%
  left_join(arm %>% select(trial, frame, time, participant_ID, side, up, fwd,
                           v_side, v_up, v_fwd, wrist_speed),
            by = c("trial", "frame"))


# 4. Validate throws using elbow check

# Elbow angle in degrees (180 = straight)
elbow_angle <- function(d) {
  a <- as.matrix(d[paste0("Shoulder_", names(AXES))]) - as.matrix(d[paste0("Elbow_", names(AXES))])
  b <- as.matrix(d[paste0("Wrist_", names(AXES))])    - as.matrix(d[paste0("Elbow_", names(AXES))])
  cos_angle <- rowSums(a * b) / sqrt(rowSums(a^2) * rowSums(b^2))
  acos(pmin(pmax(cos_angle, -1), 1)) * 180 / pi
}

arm <- arm %>%
  mutate(elbow = elbow_angle(arm)) %>%
  group_by(trial) %>%
  mutate(
    elbow_speed = rate(lowpass(elbow), time),
    elbow_z     = (elbow_speed - mean(elbow_speed, na.rm = TRUE)) / sd(elbow_speed, na.rm = TRUE),
    elbow_peak  = !is.na(elbow_z) & elbow_z >= Z_CUTOFF &
      elbow_z >= lag(elbow_z, default = -Inf) & elbow_z > lead(elbow_z, default = -Inf)
  ) %>%
  ungroup()

# Time from the release to the nearest elbow peak (- = elbow peaked first)
nearest_elbow_peak <- function(trial_no, release) {
  lags <- arm$time[arm$trial == trial_no & arm$elbow_peak] - release
  if (length(lags) == 0) NA_real_ else lags[which.min(abs(lags))]
}

throws <- throws %>%
  mutate(elbow_lag = map2_dbl(trial, time, nearest_elbow_peak),
         elbow_ok  = !is.na(elbow_lag) & abs(elbow_lag) <= ELBOW_WINDOW_S)

cat("\nThrows found and passing the elbow check:\n")
throws %>% group_by(trial) %>%
  summarise(found = n(), elbow_ok = sum(elbow_ok), median_lag_s = median(elbow_lag)) %>%
  print()

# Plot: identified throws. Trial 1 is shifted 50 s left (no throws in that part).
plot_time <- function(trial, time) time - if_else(trial == 1, 50, 0)

p_throws <- arm %>%
  mutate(time = plot_time(trial, time)) %>%
  filter(time >= 0) %>%
  ggplot(aes(time, v_fwd)) +
  geom_rect(data = timestamps %>%
              filter(!is.na(timestamp_s)) %>%
              mutate(time = plot_time(trial, timestamp_s)),
            aes(xmin = time - MATCH_WINDOW_S, xmax = time + MATCH_WINDOW_S,
                ymin = -Inf, ymax = Inf),
            inherit.aes = FALSE, fill = "red", alpha = 0.12) +
  geom_line(linewidth = 0.3, colour = "grey30", na.rm = TRUE) +
  geom_point(data = throws %>% mutate(time = plot_time(trial, time)),
             aes(colour = elbow_ok), size = 1.2) +
  scale_colour_manual(values = c("FALSE" = "green3", "TRUE" = "blue"),
                      labels = c("FALSE" = "Wrist checked only", "TRUE" = "Wrist and elbow checked")) +
  facet_wrap(~ trial_label(trial), ncol = 2) +
  labs(x = "Time (s)", y = "Forward wrist speed (m/s)", colour = "Identified release frame",
       title = "Identified release frames",
       subtitle = "Red bands: footage timestamps +/- 2 s",
       caption = "Trial 1 is shifted 50 s to the left (no throws in that part).")
print(p_throws)

# 5. Add cup, distance and hit/miss

hits <- trials %>%
  select(trial, starts_with("Cup ")) %>%
  pivot_longer(-trial, names_to = c("cup_no", "throw_at_cup"),
               names_pattern = "Cup (\\d) Throw (\\d)",
               names_transform = as.integer, values_to = "result") %>%
  mutate(hit = as.integer(result == "Hit")) %>%
  select(-result)

throws <- throws %>%
  left_join(trials %>% select(trial, cups_order = `Cups order`), by = "trial") %>%
  mutate(block        = (throw_no - 1) %/% 5 + 1,
         throw_at_cup = as.integer((throw_no - 1) %% 5 + 1),
         cup_no       = as.integer(str_sub(cups_order, block, block)),
         cup_distance = 1 + cup_no * 0.5,
         wrist_cup_dist = sqrt((fwd - cup_distance)^2 + side^2 + (up - RIM_HEIGHT)^2)) %>%
  left_join(hits, by = c("trial", "cup_no", "throw_at_cup")) %>%
  filter(!is.na(hit)) %>%
  mutate(outcome = factor(if_else(hit == 1, "Hit", "Miss"), c("Miss", "Hit")))

# Saved for checking the release frames against the videos
throws %>%
  transmute(trial_no = trial, throw_no, participant_ID, frame, time, cup_no,
            wrist_cup_dist, wrist_speed, hit, elbow_ok = as.integer(elbow_ok)) %>%
  write_csv("throws_identified.csv")

# Plot: hits per cup
p_hits <- throws %>%
  group_by(cup_distance) %>%
  summarise(hits = sum(hit), n = n()) %>%
  ggplot(aes(cup_distance, hits / n)) +
  geom_col(width = 0.3, fill = OUTCOME_COLOURS["Hit"]) +
  geom_text(aes(label = paste0(hits, "/", n)), vjust = -0.5) +
  scale_x_continuous(breaks = 1 + 1:5 * 0.5) +
  scale_y_continuous(labels = scales::percent, expand = expansion(c(0, 0.12))) +
  labs(x = "Cup distance (m)", y = "Throws that hit", title = "Hit rate by cup distance")
print(p_hits)


# 6. Predict where each throw lands using physics
# The ball starts with the wrist's position and velocity at release and flies
# under gravity only, down to the cup rim (or to the table, if it never gets as
# high as the rim). Miss distance = distance from there to the cup centre.

# Time until a ball at height y0 with upward speed vy comes down to height h
time_to_height <- function(y0, vy, h) {
  disc <- vy^2 + 2 * G * (y0 - h)
  if_else(disc >= 0, (vy + sqrt(pmax(disc, 0))) / G, NA_real_)
}

throws <- throws %>%
  filter(!is.na(v_fwd), !is.na(v_up), !is.na(v_side)) %>%
  mutate(
    t_rim     = time_to_height(up, v_up, RIM_HEIGHT),
    t_land    = coalesce(t_rim, time_to_height(up, v_up, TABLE_HEIGHT)),
    land_fwd  = fwd + v_fwd * t_land,
    land_side = side + v_side * t_land,
    long_miss = land_fwd - cup_distance,          # + = long, - = short
    miss_dist = sqrt(long_miss^2 + land_side^2),
    # Speed needed to reach the cup at the throw's own angle and height
    angle        = atan2(v_up, v_fwd),
    range        = cup_distance - fwd,
    needed_sq    = G * range^2 / (2 * cos(angle)^2 * (up - RIM_HEIGHT + range * tan(angle))),
    speed_needed = sqrt(if_else(needed_sq > 0, needed_sq, NA_real_)),
    speed_actual = sqrt(v_up^2 + v_fwd^2)
  )

cat("\n===== Predicted landing points =====\n")
throws %>%
  summarise(throws = n(), hits = sum(hit),
            reach_rim_height = sum(!is.na(t_rim)),
            land_in_cup = sum(miss_dist <= CUP_RADIUS),
            land_short = sum(long_miss < 0),
            median_speed_vs_needed = median(speed_actual / speed_needed, na.rm = TRUE)) %>%
  glimpse()

cat("\nBy cup:\n")
throws %>% group_by(cup_no) %>%
  summarise(n = n(), hits = sum(hit), median_long_miss = median(long_miss),
            median_miss = median(miss_dist), share_short = mean(long_miss < 0)) %>%
  print()

cat("\nBy outcome:\n")
throws %>% group_by(outcome) %>%
  summarise(n = n(), median_long_miss = median(long_miss),
            median_miss = median(miss_dist), share_short = mean(long_miss < 0)) %>%
  print()

# Plot: measured speed against the speed needed
p_speed <- throws %>%
  filter(!is.na(speed_needed)) %>%
  arrange(outcome) %>%
  ggplot(aes(speed_needed, speed_actual, colour = outcome)) +
  geom_abline(linetype = "dashed", colour = "grey40") +
  geom_point(size = 2, alpha = 0.85) +
  scale_x_log10() +
  scale_y_log10() +
  scale_colour_manual(values = OUTCOME_COLOURS) +
  labs(x = "Speed needed to reach the cup (m/s, log scale)",
       y = "Measured wrist speed (m/s, log scale)", colour = NULL,
       title = "Measured and needed release speed",
       subtitle = "Dashed line = exactly fast enough. Points below it are too slow.")
print(p_speed)

# Plot: predicted landing point against the cup
p_land <- throws %>%
  arrange(outcome) %>%
  ggplot(aes(cup_distance, land_fwd, colour = outcome)) +
  geom_abline(linetype = "dashed", colour = "grey40") +
  geom_jitter(width = 0.08, height = 0, size = 2, alpha = 0.85) +
  scale_colour_manual(values = OUTCOME_COLOURS) +
  labs(x = "Cup distance (m)", y = "Predicted landing point, forward (m)", colour = NULL,
       title = "Where the throws would land, from wrist release kinematics",
       subtitle = "Dashed line = landing on the cup. Points below it fall short.")
print(p_land)
ggsave("predicted_landing_by_cup.png", p_land, width = 8, height = 6, dpi = 150)


# 7. Model: hit ~ miss_distance + (1 | participant) on the throws that passed
# the elbow and on all throws. A second model adds the wrist-to-cup distance.

library(lme4)

fit_model <- function(formula, data) {
  glmer(formula, data = data, family = binomial, nAGQ = 10)
}

# Odds ratios with 95% profile confidence intervals (Wald if profiling fails)
odds_ratios <- function(model) {
  ci <- tryCatch(suppressMessages(confint(model, method = "profile", parm = "beta_")),
                 error = function(e) confint(model, method = "Wald", parm = "beta_"))
  cf <- summary(model)$coefficients
  tibble(term = rownames(cf), OR = exp(cf[, "Estimate"]),
         low = exp(ci[, 1]), high = exp(ci[, 2]), p = cf[, "Pr(>|z|)"]) %>%
    filter(term != "(Intercept)")
}

# Chance that a random hit gets a higher prediction than a random miss (0.5 = guessing)
auc <- function(pred, hit) {
  n1 <- sum(hit == 1); n0 <- sum(hit == 0)
  (sum(rank(pred)[hit == 1]) - n1 * (n1 + 1) / 2) / (n1 * n0)
}

# Predicted hit probability with a 95% confidence band, for an average participant
model_curve <- function(model, data) {
  grid <- tibble(miss_dist = seq(min(data$miss_dist), max(data$miss_dist), length.out = 200))
  X    <- cbind(1, (grid$miss_dist - mean(data$miss_dist)) / sd(data$miss_dist))
  fit  <- as.vector(X %*% fixef(model))
  se   <- sqrt(rowSums((X %*% as.matrix(vcov(model))) * X))
  grid %>% mutate(prob = plogis(fit), low = plogis(fit - 1.96 * se), high = plogis(fit + 1.96 * se))
}

datasets <- list("Elbow check passed" = filter(throws, elbow_ok), "All throws" = throws) %>%
  map(~ mutate(.x, miss_z = as.numeric(scale(miss_dist)),
                   dist_z = as.numeric(scale(wrist_cup_dist))))

curves <- list()
for (name in names(datasets)) {
  d      <- datasets[[name]]
  m_null <- fit_model(hit ~ 1 + (1 | participant_ID), d)
  m_miss <- fit_model(hit ~ miss_z + (1 | participant_ID), d)
  m_dist <- fit_model(hit ~ miss_z + dist_z + (1 | participant_ID), d)

  cat("\n=====", name, ":", nrow(d), "throws,", sum(d$hit), "hits =====\n")
  cat("1 SD of miss distance =", round(sd(d$miss_dist), 2), "m\n\n")
  bind_rows("Miss distance" = odds_ratios(m_miss),
            "Miss distance + cup distance" = odds_ratios(m_dist), .id = "model") %>%
    mutate(across(OR:high, ~ round(.x, 2)), p = round(p, 3)) %>%
    print()
  cat("\nCompared with a model without miss distance:\n")
  print(anova(m_null, m_miss))
  cat("\nAUC:", round(auc(predict(m_miss, re.form = NA), d$hit), 2), "\n")

  curves[[name]] <- model_curve(m_miss, d)
}

# Plot: the model
p_model <- bind_rows(curves, .id = "dataset") %>%
  ggplot(aes(miss_dist)) +
  geom_ribbon(aes(ymin = low, ymax = high), fill = "grey85") +
  geom_line(aes(y = prob), linewidth = 0.8) +
  geom_jitter(data = bind_rows(datasets, .id = "dataset") %>% arrange(outcome),
              aes(y = hit, colour = outcome), width = 0, height = 0.03, size = 1.5, alpha = 0.7) +
  scale_colour_manual(values = OUTCOME_COLOURS) +
  scale_y_continuous(labels = scales::percent) +
  facet_wrap(~ fct_inorder(dataset)) +
  labs(x = "Predicted miss distance (m)", y = "Probability of a hit", colour = NULL,
       title = "Hit model: does a smaller predicted miss mean more hits?",
       subtitle = "Line = model with 95% confidence band. Dots = throws (top: hits, bottom: misses).")
print(p_model)
ggsave("hit_model.png", p_model, width = 9, height = 5, dpi = 150)
