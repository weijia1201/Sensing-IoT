#pragma once

#include <cmath>
#include <stdint.h>

constexpr int8_t INVALID_STATE = -1;
constexpr uint32_t AUTOMATIC_RUN_MS = 5000;
constexpr uint32_t AUTOMATIC_COOLDOWN_MS = 5000;

struct CareState {
  int8_t soil;
  int8_t temperature;
  int8_t light;
};

inline CareState classifyCare(int soilAdc, float tempC, bool lightValid, int lux) {
  CareState state;
  state.soil = soilAdc <= 0 || soilAdc >= 4095 ? INVALID_STATE :
               soilAdc > 2100 ? 0 : soilAdc < 1400 ? 2 : 1;
  state.temperature = !std::isfinite(tempC) || tempC < -55.0f || tempC > 125.0f ||
                      tempC == 85.0f ? INVALID_STATE : tempC < 20.0f ? 0 : tempC > 28.0f ? 2 : 1;
  state.light = lightValid ? (lux >= 65 ? 1 : 0) : INVALID_STATE;
  return state;
}

inline bool validCare(CareState state) {
  return state.soil != INVALID_STATE && state.temperature != INVALID_STATE &&
         state.light != INVALID_STATE;
}

class DryConfirmation {
 public:
  bool update(CareState state) {
    if (!validCare(state) || state.soil != 0) {
      reset();
    } else if (count_ < required_) {
      ++count_;
    }
    return count_ == required_;
  }

  void reset() { count_ = 0; }

 private:
  static constexpr uint8_t required_ = 3;
  uint8_t count_ = 0;
};
