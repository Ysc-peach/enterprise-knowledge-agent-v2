<script setup>
defineProps({
  steps: { type: Array, default: () => [] },
})
</script>

<template>
  <el-collapse v-if="steps.length" class="trace">
    <el-collapse-item :title="`执行轨迹（${steps.length} 步）`">
      <el-timeline>
        <el-timeline-item
          v-for="(s, si) in steps"
          :key="si"
          :timestamp="`${s.ms}ms`"
          placement="top"
        >
          <b>{{ s.node }}</b>
          <span class="trace-detail">
            <template v-for="(v, k) in s" :key="k">
              <template v-if="k !== 'node' && k !== 'ms'"> · {{ k }}={{ v }}</template>
            </template>
          </span>
        </el-timeline-item>
      </el-timeline>
    </el-collapse-item>
  </el-collapse>
</template>

<style scoped>
.trace {
  margin-top: 8px;
}
.trace-detail {
  color: var(--el-text-color-secondary);
  font-size: var(--el-font-size-extra-small);
}
</style>
