<script setup>
import { computed, ref, watch } from 'vue'

const REASONS = ['答案错误', '与问题无关', '文不对题', '信息过时', '其他']

const props = defineProps({
  open: { type: Boolean, default: false },
})

const emit = defineEmits(['confirm', 'cancel'])

const reason = ref(REASONS[0])
const comment = ref('')

watch(
  () => props.open,
  (val) => {
    if (val) {
      reason.value = REASONS[0]
      comment.value = ''
    }
  }
)

const visible = computed({
  get: () => props.open,
  set: (v) => {
    if (!v) emit('cancel')
  },
})

function submit() {
  emit('confirm', {
    reason: reason.value || null,
    comment: comment.value.trim() || null,
  })
}
</script>

<template>
  <el-dialog
    v-model="visible"
    title="这条回答有什么问题？"
    width="420px"
    :close-on-click-modal="false"
  >
    <el-radio-group v-model="reason" class="fb-reasons">
      <el-radio v-for="r in REASONS" :key="r" :value="r">{{ r }}</el-radio>
    </el-radio-group>
    <el-input
      v-model="comment"
      type="textarea"
      :rows="3"
      maxlength="500"
      show-word-limit
      placeholder="补充一下具体情况（可选），比如正确答案应该是什么"
    />
    <template #footer>
      <el-button @click="emit('cancel')">取消</el-button>
      <el-button type="primary" @click="submit">提交</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.fb-reasons {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 12px;
}
</style>
